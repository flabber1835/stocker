"""A listing change needs more than a ticker or an unconfirmed pair of symbols."""

from datetime import datetime, timezone
from decimal import Decimal as D
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_books as books, aegis_panel as panel, v3_actions
from test_aegis_actions import OTHER
from test_aegis_books import CODE, DAY, KEY, asset, capture, frame, terms


def renamed(*, key=KEY, code=CODE, **fields):
    seed, obs = frame()
    event = dict(id=str(UUID(int=77)), old_symbol="T0", old_cusip=CODE, new_symbol="NEW",
                 new_cusip=code, process_date=str(DAY))
    obs.actions = capture(name_changes=[dict(event, **fields)])
    old = obs.eligible.pop(KEY)
    old.asset.ticker = "NEW"
    old.asset.asset_id = key
    obs.eligible[key] = old
    obs.catalog.entries = obs.eligible.copy()
    obs.prices.equities["NEW"] = obs.prices.equities.pop("T0")
    return seed, obs


def test_current_ticker_change_keeps_prior_signals_and_economic_identity():
    seed, obs = renamed()
    cross = panel.roll(seed, obs, capture(), cusips={str(KEY): CODE})
    new = cross.assets[str(KEY)]
    assert new["ticker"] == "NEW" and new["sid"] == "S0" and new["issuer"] == "I0"
    assert not cross.events and not cross.identities and cross.quotes["S0"].raw_open == 49
    assert new["closes"] == asset()["closes"][1:] + [50.]
    assert seed["assets"][str(KEY)] == asset()


def test_same_name_change_needs_current_issuer_and_new_cusip():
    seed, obs = frame()
    obs.receipt.captured_at = datetime(2026, 12, 28, 21, 35, tzinfo=timezone.utc)
    prior = seed["assets"][str(KEY)]
    prior["issuer"] = "SEC_CIK:52"
    confirmed = NS(resolve=lambda a, d, t: "SEC_CIK:0000000052", digest="a" * 64,
                   observed=obs.receipt.captured_at, valid_at=lambda t: t == obs.receipt.captured_at)
    row = dict(id=str(UUID(int=8)), process_date=str(DAY), old_symbol="T0", new_symbol="T0",
               old_cusip=CODE, new_cusip=OTHER)
    obs.actions = capture(name_changes=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips={str(KEY): OTHER})
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), reference=confirmed)
    cross = panel.roll(seed, obs, capture(), cusips={str(KEY): OTHER}, reference=confirmed)
    assert cross.assets[str(KEY)]["cusip"] == OTHER and not cross.events
    assert cross.assets[str(KEY)]["issuer"] == prior["issuer"] and prior["cusip"] == CODE


def test_same_listing_id_does_not_prove_a_new_cusip_and_new_symbol_are_a_simple_rename():
    seed, obs = renamed(code=OTHER)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips={str(KEY): OTHER})


@pytest.mark.parametrize("binding", ["verified", "absent", "null"])
def test_unowned_same_uuid_rename_without_live_binding_starts_a_new_warmup(binding):
    seed, obs = renamed()
    seed["books"] = frame(False)[0]["books"]
    old = seed["assets"][str(KEY)]
    if binding == "absent":
        del old["cusip"]
    elif binding == "null":
        old["cusip"] = None
    old.update(scale=2., issuer_evidence="f" * 64)
    retained = old.copy()
    seed["announcements"] = {str(KEY): [dict(due="2027-01-05", fingerprint="a" * 64)]}
    cross = panel.roll(seed, obs, capture(), adjustments={})
    current = cross.assets[str(KEY)]
    assert current["ticker"] == "NEW" and current["sid"] == str(KEY) and not current.get("cusip")
    assert current["issuer"] == "UNRESOLVED:" + str(KEY) and "issuer_evidence" not in current
    assert current["scale"] == 1. and cross.announcements == seed["announcements"]
    assert current["closes"] == [None] * 253 + [50.] and current["dollars"] == [0.] * 19 + [20e6]
    assert not cross.events and not cross.quotes and seed["assets"][str(KEY)] == retained


@pytest.mark.parametrize("prior", [CODE, None])
@pytest.mark.parametrize("fault", ["owned", "leader", "entries", "claims", "cooling", "preference", "figi",
                                   "no_terms", "code", "reused", "competition", "completed"])
def test_unowned_rename_cannot_drop_an_obligation_or_reuse_an_identity(fault, prior):
    seed, obs = renamed()
    seed["assets"][str(KEY)]["cusip"] = prior
    if fault != "owned":
        seed["books"] = frame(False)[0]["books"]
    p = seed["books"][books.MAIN]
    ref = NS(security_id="S0")
    if fault in {"entries", "claims", "cooling", "preference"}:
        p.book = p.book.model_copy(update={fault: ref if fault == "preference" else (ref,)})
    elif fault == "leader":
        seed["prices"] = {"S0": asset()["raw"]}
    elif fault == "figi":
        obs.eligible[KEY].decision.composite = "changed"
    elif fault == "no_terms":
        obs.actions = capture()
    elif fault == "code":
        seed["assets"][str(KEY)]["cusip"] = ""
    elif fault == "reused":
        obs.actions.groups["name_changes"][0]["new_cusip"] = OTHER
    elif fault == "competition":
        obs.actions.groups.update(forward_splits=[terms(old_rate=1, new_rate=2)])
    completed = {"T0": (CODE, D("45"))} if fault == "completed" else {}
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), completed=completed)


@pytest.mark.parametrize("state", ["assets", "identities"])
@pytest.mark.parametrize("collision", [dict(ticker="T0"), dict(ticker="NEW"), dict(cusip=CODE),
                                       dict(sid=str(KEY)), dict(sid="S0"), dict(figi=["other", "class"])])
def test_unbound_restart_rejects_reused_prior_identity(state, collision):
    seed, obs = renamed()
    seed["books"] = frame(False)[0]["books"]
    del seed["assets"][str(KEY)]["cusip"]
    rival = dict(asset(1), cusip=OTHER, figi=["other", "different"]) | collision
    seed.setdefault(state, {})[str(UUID(int=8))] = rival
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={})


@pytest.mark.parametrize("fault", ["issuer_conflict", "issuer_successor", "event_code", "action_code",
                                   "bound", "other_binding", "other_deal", "catalog_symbol", "catalog_figi",
                                   "leader", "helper_claim", "right", "contradiction"])
def test_unbound_restart_never_infers_identity_or_erases_conflicts(fault):
    seed, obs = renamed()
    seed["books"] = frame(False)[0]["books"]
    old = seed["assets"][str(KEY)]
    del old["cusip"]
    other = UUID(int=8)
    cusips, completed = {}, {}
    if fault.startswith("issuer_"):
        old[fault] = "SEC_CIK:123"
    elif fault == "event_code":
        obs.actions.groups["name_changes"][0].update(old_cusip="037833101", new_cusip="037833101")
    elif fault == "action_code":
        obs.actions.groups.update(forward_splits=[terms(symbol="OTHER", old_rate=1, new_rate=2)])
    elif fault in ("bound", "other_binding"):
        cusips[str(KEY if fault == "bound" else other)] = CODE
    elif fault == "other_deal":
        completed["OTHER"] = (CODE, D("45"))
    elif fault.startswith("catalog_"):
        ticker = "T0" if fault == "catalog_symbol" else "OTHER"
        share_class = "class" if fault == "catalog_figi" else "different"
        obs.catalog.entries[other] = NS(asset=NS(ticker=ticker), decision=NS(composite="other", share_class=share_class))
    elif fault == "leader":
        seed["prices"][str(KEY)] = old["raw"]
    elif fault == "helper_claim":
        book = seed["books"][books.MAIN].book
        seed["books"]["helper"] = NS(book=book.model_copy(update=dict(claims=(NS(security_id=str(KEY)),))))
    elif fault == "right":
        seed["receivables"] = {"deal:S0": dict(sid="S0", ticker="T0", cusip=CODE)}
    elif fault == "contradiction":
        old["cusip"] = OTHER
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips=cusips, completed=completed,
                   entitlements={} if fault == "right" else None)


@pytest.mark.parametrize("source", ["notice", "earlier"])
def test_unbound_restart_cannot_hide_a_missing_due_action(source):
    seed, obs = renamed()
    seed["books"] = frame(False)[0]["books"]
    del seed["assets"][str(KEY)]["cusip"]
    previous = capture()
    if source == "notice":
        seed["announcements"] = {str(KEY): [dict(due=str(DAY), fingerprint="a" * 64)]}
    else:
        row = terms(symbol="OTHER", process_date=seed["session"], old_rate=1, new_rate=2)
        previous = capture(forward_splits=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, previous, adjustments={})


def test_uuid_change_needs_issuer_confirmation_and_matching_share_identity():
    key = UUID(int=9)
    seed, obs = renamed(key=key, code=OTHER)
    obs.receipt.captured_at = datetime(2026, 12, 28, 21, 35, tzinfo=timezone.utc)
    prior = seed["assets"][str(KEY)]
    prior["issuer"] = "SEC_CIK:52"
    confirmed = NS(resolve=lambda a, d, t: "SEC_CIK:0000000052", digest="a" * 64,
                   observed=obs.receipt.captured_at, valid_at=lambda t: t == obs.receipt.captured_at)
    supplied = {str(key): OTHER}
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips=supplied)
    projected = panel.roll(seed, obs, capture(), cusips=supplied, reference=confirmed)
    updated = projected.assets[str(key)]
    assert projected.assets.keys() == {str(key)} and not projected.identities
    assert updated["sid"] == "S0" and updated["issuer"] == prior["issuer"]
    assert updated["cusip"] == OTHER and updated["issuer_evidence"] == confirmed.digest
    assert seed["assets"].keys() == {str(KEY)}
    wrong = NS(resolve=lambda a, d, t: "SEC_CIK:0000000053", digest="c" * 64,
               observed=obs.receipt.captured_at, valid_at=lambda t: t == obs.receipt.captured_at)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips=supplied, reference=wrong)
    obs.eligible[key].decision.share_class = "OTHER"
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips=supplied, reference=confirmed)


@pytest.mark.parametrize("fields", [dict(old_cusip=OTHER), dict(new_cusip=OTHER), dict(new_symbol="OTHER"),
                                    dict(process_date="2026-12-29"), dict(extra=1), dict(id=str(UUID(int=0)))])
def test_unverified_change_never_crosses_a_listing_boundary(fields):
    seed, obs = renamed(**fields)
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), cusips={str(KEY): CODE})


def test_rename_may_not_hide_an_old_or_new_symbol_event():
    for name in ("T0", "NEW"):
        seed, obs = renamed()
        obs.actions.groups.update(forward_splits=[terms(symbol=name, cusip=OTHER, old_rate=1, new_rate=2)])
        with pytest.raises(ValueError):
            panel.roll(seed, obs, capture(), cusips={str(KEY): CODE})


def test_changed_cusip_reverse_split_keeps_slot_and_rebases_marks_once():
    seed, obs = frame()
    row = terms(old_cusip=CODE, new_cusip=OTHER, new_rate=D(1), old_rate=D(4))
    del row["cusip"]
    obs.actions = capture(reverse_splits=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), adjustments={})
    cross = panel.roll(seed, obs, capture(), cusips={str(KEY): OTHER})
    assert cross.assets[str(KEY)]["cusip"] == OTHER
    assert cross.quotes["S0"].signal_open == D("12.25")
    assert cross.assets[str(KEY)]["closes"][-1] == 12.5
    assert cross.events["S0"] == (v3_actions.Split(security_id="S0", ratio=D(".25")),)
    market = NS(session=DAY, events=cross.events["S0"], quotes=cross.quotes)
    settled = books.delayed_settlement(seed["books"][books.MAIN].book, market, {})
    assert settled.holdings[0].slot == 0 and settled.holdings[0].shares == D(".625")
    assert seed["assets"][str(KEY)] == asset()
