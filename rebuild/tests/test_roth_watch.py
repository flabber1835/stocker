"""Generic, unbound future notices. Exercise both real panel paths without a broker."""

from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import Mock, call
from uuid import UUID

import pytest

from aegis_capture import rate_rule, watch
from stocker_batch import aegis_panel
from stocker_batch.planning import PlanningRefused
from test_aegis_amendments import NATIVE
import test_roth_rate_rollover as market
from test_roth_spin import FAMILY, _row, _watch


def _case(*, alternate=False, cash=False):
    # Different symbols, listing IDs, event, observation date and economic dates.
    if alternate:
        symbol, name, code, recipient = "LEAF", "SUNVV", "023135106", "88160R101"
        prior, day = date(2026, 12, 29), date(2026, 12, 30)
        record, due, number = "2026-12-22", "2027-01-06", 940
    else:
        symbol, name, code, recipient = "WIND", "SEAVV", "594918104", "02079K305"
        prior, day = market.PRIOR, market.DEC
        record, due, number = "2026-12-21", "2027-01-04", 800
    parent, peer, child = keys = tuple(str(UUID(int=number + i)) for i in range(3))
    universe = market._assets()
    for i, (key, ticker) in enumerate(zip(keys, (symbol, symbol + "V", name), strict=True)):
        asset = universe.pop(str(UUID(int=25 - i)))
        asset.update(ticker=ticker, issuer=f"SEC_CIK:{number + i}", sid=str(number + i))
        universe[key] = asset
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(market, "_assets", lambda: deepcopy(universe))
        patch.setattr(market, "PRIOR", prior)
        patch.setattr(market, "DEC", day)
        tip, _ = market._seed()
        obs = market._obs(day, "0.832" if cash else None)
    state = tip.state
    for key in (peer, child):
        del state["prices"][universe[key]["sid"]]
    previous = market._terms(prior, "1" if cash else None)
    old = _row(id=str(UUID(int=number + 10)), source_symbol=symbol, source_cusip=code,
               new_symbol=symbol, new_cusip=code, record_date=record, ex_date=due,
               payable_date=due, process_date=due)
    new = dict(old, new_symbol=name, new_cusip=recipient)
    previous.groups[FAMILY] = [old]
    obs.actions.groups[FAMILY] = [new]
    state["announcements"] = {parent: [_watch(old)]}
    return NS(state=state, obs=obs, previous=previous, terms=deepcopy(NATIVE), old=old, new=new,
              parent=parent, child=child, peer=peer)


def _compare(c, unheld=lambda *_: True):
    return watch.compare(c.state, c.obs, c.previous, c.terms, unheld=unheld)


def _tip(c, cross):
    """Supply only the tested post-close fields. The integration suite advances the controller."""
    day = c.obs.receipt.session
    prices = {v["sid"]: v["raw"] for k, v in cross.assets.items() if k not in (c.parent, c.child, c.peer)}
    books = {k: p.model_copy(update={"book": p.book.model_copy(update={"session": day})})
             for k, p in c.state["books"].items()}
    return dict(c.state, session=str(day), assets=cross.assets, identities=cross.identities, books=books,
                prices=prices, announcements=cross.announcements)


@pytest.mark.parametrize("cash", [False, True])
@pytest.mark.parametrize("alternate", [False, True])
def test_future_watch_is_not_an_identity_binding_or_a_delivery(alternate, cash):
    c = _case(alternate=alternate, cash=cash)
    before = deepcopy(c)
    with pytest.raises(PlanningRefused) as refused:
        rate_rule.rate_screen(c.state, c.obs, c.previous, c.terms, unheld=lambda *_: True)
    assert refused.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
    history = Mock(return_value=True)
    actual, reference, audit, proof = _compare(c, history)
    assert actual == reference and actual is not reference
    assert actual.announcements == {k: [_watch(c.new)] for k in (c.parent, c.child)}
    assert list(actual.announcements) == sorted(actual.announcements)
    assert actual.unsupported == {k: [(c.new["ex_date"], False)] for k in (c.parent, c.child)}
    assert not (actual.payments or actual.events or actual.receivables)
    assert all(not actual.assets[k].get("cusip") for k in (c.parent, c.peer, c.child))
    parent = c.state["assets"][c.parent]
    assert call(date.fromisoformat(c.old["record_date"]), parent["sid"], parent["ticker"]) in history.mock_calls
    assert audit[-1]["rule"] == "spin-watch" and audit[-1]["symbol"] == parent["ticker"]
    assert [r["rule"] for r in audit[:-1]] == (["unowned-rate"] if cash else [])
    proof.check_tip(_tip(c, actual))
    assert c == before


@pytest.mark.parametrize("value", [None, False, 1])
def test_record_absence_and_cash_absence_are_independent(value):
    c = _case(cash=True)
    for target in (c.new["source_symbol"], "ESLT"):
        with pytest.raises(ValueError):
            _compare(c, lambda day, sid, name: value if name == target else True)


@pytest.mark.parametrize("field,value", [
    ("new_rate", Decimal("1.0")), ("source_rate", Decimal("2")), ("source_rate", True),
    ("new_rate", 1), ("new_rate", "1"), ("record_date", "2026-12-22"),
    ("effective_date", "2027-01-04"), ("ex_date", "2027-01-05"), ("process_date", "2026-12-30"),
    ("payable_date", "2027-01-05"), ("source_cusip", "023135106"), ("source_symbol", "OTHER"),
    ("new_cusip", "594918104"), ("new_symbol", "WIND"), ("new_cusip", "02079K306"),
    ("id", str(UUID(int=42))), ("unexpected", "ignored"),
])
def test_changed_or_ambiguous_terms_stay_held(field, value):
    c = _case()
    c.new[field] = value
    with pytest.raises(ValueError):
        _compare(c)


@pytest.mark.parametrize("fault", [
    "not-duplicate", "zero-rate", "due", "missing", "duplicate", "another-action", "prior-alias",
    "extra-carry", "lost-carry", "wrong-carry", "issuer", "directory", "collision", "completed",
])
def test_disputed_scope_is_not_silently_narrowed(fault):
    c = _case()
    if fault == "not-duplicate":
        c.old["new_cusip"] = "023135106"
    elif fault == "zero-rate":
        c.old["new_rate"] = c.new["new_rate"] = Decimal(0)
    elif fault == "due":
        for row in (c.old, c.new):
            row.update(ex_date=str(market.DEC), process_date=str(market.DEC), payable_date=str(market.DEC))
    elif fault == "missing":
        c.obs.actions.groups[FAMILY].clear()
    elif fault == "duplicate":
        c.obs.actions.groups[FAMILY].append(c.new.copy())
    elif fault == "another-action":
        c.obs.actions.groups[FAMILY].append(dict(c.new, id=str(UUID(int=900))))
    elif fault == "prior-alias":
        c.state["identities"] = {"alias": dict(c.state["assets"][c.child], sid="444", ticker="OTHER")}
    elif fault == "issuer":
        c.state["assets"][c.parent]["issuer"] = "UNRESOLVED:" + c.parent
    elif fault == "directory":
        c.terms["cusips"][c.peer] = c.new["new_cusip"]
    elif fault == "collision":
        uid = UUID(int=1100)
        entry = c.obs.catalog.entries[UUID(c.parent)]
        asset = entry.asset.model_copy(update={"ticker": "ALT", "asset_id": uid})
        c.obs.catalog.entries[uid] = replace(entry, asset=asset, decision=entry.decision.model_copy(
            update={"status": "excluded"}))
    elif fault == "completed":
        c.terms["completed"]["OTHER"] = (c.new["new_cusip"], Decimal(1))
        c.terms["entitlements"]["OTHER"] = (*c.terms["completed"]["OTHER"], Decimal(0))
    c.state["announcements"] = {c.parent: [_watch(c.old)]}
    if fault == "lost-carry":
        c.state["announcements"].clear()
    elif fault == "extra-carry":
        c.state["announcements"][c.peer] = [_watch(c.old)]
    elif fault == "wrong-carry":
        c.state["announcements"][c.parent] = [_watch(c.new)]
    with pytest.raises(ValueError):
        _compare(c)


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("fault", ["holdings", "entries", "pending", "preference", "cooling", "claims", "right"])
def test_any_exposure_even_in_a_helper_or_alternate_listing_is_held(fault, after):
    c = _case()
    if after:
        actual, _, _, proof = _compare(c)
        state = _tip(c, actual)
    else:
        state = c.state
    key = c.peer if fault in ("claims", "cooling", "preference") else c.child
    asset = state["assets"][key]
    if fault == "right":
        state["receivables"] = {"right": dict(sid=asset["sid"], ticker=asset["ticker"],
                                                cusip=c.new["new_cusip"], family="cash_dividends",
                                                effective=c.old["record_date"])}
    else:
        last = next(reversed(state["books"]))
        p = state["books"][last]
        item = NS(security_id=asset["sid"], issuer_id=asset["issuer"])
        book = p.book.model_copy(update={fault: item if fault == "preference" else (item,)})
        state["books"][last] = p.model_copy(update={"book": book})
    with pytest.raises(ValueError):
        if after:
            proof.check_tip(state)
        else:
            _compare(c)


@pytest.mark.parametrize("fault", ["parent", "child", "peer", "duplicate", "stale", "bound"])
def test_postclose_cannot_introduce_exposure_or_lose_either_watch(fault):
    c = _case()
    actual, _, _, proof = _compare(c)
    state = deepcopy(_tip(c, actual))
    if fault in ("parent", "child", "peer"):
        asset = state["assets"][getattr(c, fault)]
        state["prices"][asset["sid"]] = asset["raw"]
    elif fault == "duplicate":
        state["announcements"][c.child] *= 2
    elif fault == "stale":
        state["announcements"][c.parent] = [_watch(c.old)]
    else:
        state["assets"][c.parent]["cusip"] = c.new["source_cusip"]
    with pytest.raises(ValueError):
        proof.check_tip(state)


@pytest.mark.parametrize("fault", ["price", "warning", "ordering", "payment", "mutated-prior"])
def test_collateral_changes_cannot_hide_in_the_warning_projection(monkeypatch, fault):
    c = _case()
    original = aegis_panel.roll
    compared = []

    def changed(snapshot, observation, previous, **kwargs):
        panel = original(snapshot, observation, previous, **kwargs)
        compared.append(observation is c.obs)
        if observation is c.obs:
            if fault == "price":
                panel.quotes.pop(c.state["assets"][c.parent]["sid"])
            elif fault == "warning":
                del panel.unsupported[c.child]
            elif fault == "ordering":
                panel = replace(panel, announcements=dict(reversed(panel.announcements.items())))
            elif fault == "payment":
                panel.payments["extra"] = c.new["ex_date"]
        elif fault == "mutated-prior":
            c.old["source_rate"] = Decimal("1.0")
        return panel

    monkeypatch.setattr(aegis_panel, "roll", changed)
    with pytest.raises(ValueError):
        _compare(c)
    assert compared == [True, False]


@pytest.mark.parametrize("fault", ["peer-issuer", "stem", "isin", "weekend"])
def test_secondary_overlap_and_nonmarket_dates_are_vetoes(fault):
    c = _case(cash=True)
    if fault == "peer-issuer":
        c.state["assets"][str(UUID(int=2))]["issuer"] = c.state["assets"][c.peer]["issuer"]
    elif fault == "stem":
        uid = UUID(int=2)
        row = c.state["assets"][str(uid)]
        old = row["ticker"]
        row["ticker"] = c.new["new_symbol"][:-2]
        item = c.obs.catalog.entries[uid]
        c.obs.catalog.entries[uid] = replace(item, asset=item.asset.model_copy(update={"ticker": row["ticker"]}))
        c.obs.prices.equities[row["ticker"]] = c.obs.prices.equities.pop(old)
    elif fault == "isin":
        for source in c.previous, c.obs.actions:
            source.groups["cash_dividends"].append(dict(
                source.groups["cash_dividends"][0], symbol="OTHER", id=str(UUID(int=932)),
                cusip="88160R101", rate=Decimal(1), isin="US" + c.old["source_cusip"] + "5"))
    else:
        for row in c.old, c.new:
            row["payable_date"] = row["ex_date"] = row["process_date"] = "2027-01-02"
        c.state["announcements"][c.parent] = [_watch(c.old)]
    with pytest.raises(ValueError):
        _compare(c)
