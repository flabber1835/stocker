"""Test Aegis market continuity with synthetic native observations only."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from stocker_batch import aegis_books as books, aegis_notices as notices, aegis_panel as panel
from stocker_batch import rc1_actions, v3_actions
from stocker_batch.planning import PlanningRefused
from test_aegis_books import CODE, DAY, KEY, PRIOR, asset, capture, frame, terms
from test_aegis_daily import first, launch, restart

EX = date(2026, 12, 29)


def dividend(**updates):
    row = terms(rate=".50", foreign=False, special=False, ex_date=str(EX),
                process_date="2027-01-06", payable_date="2027-01-06")
    return dict(row, **updates)


def observed(day, *dividends):
    groups = {"cash_dividends": list(dividends)}
    result = rc1_actions.Capture(day - timedelta(days=7), day + timedelta(days=90), groups)
    rc1_actions._validate(groups, result.start, result.end, set(), frozen=True)
    return result


def following(snapshot, obs, cross):
    state = dict(snapshot, session=str(DAY), assets=cross.assets, identities=cross.identities,
                 announcements=cross.announcements)
    obs.receipt.session = obs.catalog.session = EX
    equities = {k: v.model_copy(update=dict(bars=(v.bars[0].model_copy(update=dict(session=EX)),)))
                for k, v in obs.prices.equities.items()}
    obs.prices = NS(equities=equities, sessions=(EX,))
    return state


@pytest.mark.parametrize("after", [(), (dividend(rate=Decimal(".25")),),
                                   (dividend(id=str(UUID(int=41))),), (dividend(ex_date="2026-12-30"),)])
def test_announcement_disappears_or_changes_before_payment_event(after):
    state, obs = frame()
    other = dividend(id=str(UUID(int=7)), symbol="OTHER", cusip="012345678")
    earlier = observed(PRIOR, dividend(), other)
    obs.actions = observed(DAY, *after, other)
    with pytest.raises(PlanningRefused) as conflict:
        panel.roll(state, obs, earlier)
    assert conflict.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
    assert not state.get("announcements")


def test_matching_future_dividend_survives_and_releases_its_watch_on_ex_date():
    state, obs = frame()
    row = dividend(declaration_date="2026-12-20", record_date=str(EX))
    obs.actions = observed(DAY, row)
    cross = panel.roll(state, obs, observed(PRIOR, row))
    term, = cross.announcements[str(KEY)]
    assert term["due"] == str(EX) and term["event"] == row["id"]
    assert not cross.events and not cross.unsupported
    state = following(state, obs, cross)
    previous, obs.actions = obs.actions, observed(EX, row)
    next_cross = panel.roll(state, obs, previous)
    assert not next_cross.announcements
    assert next_cross.events["S0"][0].per_share == Decimal(".50")
    assert list(next_cross.payments.values()) == ["2027-01-06"]


def test_rollover_retains_a_future_notice_then_refuses_missing_due_evidence():
    # The prior capture legitimately contains Dec 18 processing. Monday's seven-day lookback cannot.
    state, obs = frame()
    earlier = observed(PRIOR, dividend(process_date="2026-12-18"))
    obs.actions = observed(DAY)
    cross = panel.roll(state, obs, earlier)
    assert cross.announcements[str(KEY)][0]["processed"] == "2026-12-18"
    state = following(state, obs, cross)
    with pytest.raises(PlanningRefused, match="announced terms"):
        panel.roll(state, obs, observed(DAY))


def test_conflict_observed_while_unheld_is_not_lost_when_security_becomes_required():
    state, obs = frame(owned=False)
    earlier = observed(PRIOR, dividend())
    obs.actions = observed(DAY)
    cross = panel.roll(state, obs, earlier)
    assert str(KEY) in cross.announcements
    state = following(state, obs, cross)
    state["prices"] = {"S0": 50.}
    with pytest.raises(PlanningRefused, match="announced terms"):
        panel.roll(state, obs, observed(DAY))


@pytest.mark.parametrize("changed", [False, True])
def test_unheld_missing_or_revised_due_split_breaks_price_continuity(changed):
    state, obs = frame(owned=False)
    row = terms(old_rate=10, new_rate=1, ex_date=str(EX), process_date=str(EX))
    cross = panel.roll(state, obs, capture(reverse_splits=[row]))
    assert str(KEY) in cross.announcements
    state = following(state, obs, cross)
    previous = obs.actions
    if changed:
        obs.actions = capture(reverse_splits=[dict(row, old_rate=5)])
    result = panel.roll(state, obs, previous)
    item = result.assets[str(KEY)]
    assert item["closes"][:-1] == [None] * 253 and item["dollars"][:-1] == [0.] * 19
    assert not result.announcements and not result.events
    obs.actions = capture(reverse_splits=[row])
    intact = panel.roll(state, obs, previous).assets[str(KEY)]
    assert intact["closes"][-2:] == [50., 5.] and intact["dollars"][-2:] == [20e6, 20e6]


@pytest.mark.parametrize("kind,row", [
    ("spin_offs", dict(source_symbol="T0")),
    ("cash_mergers", dict(acquiree_symbol="OTHER", acquiree_cusip=CODE)),
    ("rights_distributions", dict(source_symbol="T0", ex_date="2027-02-30")),
])
def test_tracked_economic_date_cannot_default_to_future_processing_date(kind, row):
    state, obs = frame()
    event = dict(row, id=str(UUID(int=401)), process_date=str(EX))
    obs.actions = capture(**{kind: [event]})
    with pytest.raises(PlanningRefused, match="economic date"):
        panel.roll(state, obs, capture())
    obs.actions = capture(**{kind: [dict(symbol="UNRELATED", id=event["id"], process_date=str(EX))]})
    assert not panel.roll(state, obs, capture()).announcements


@pytest.mark.parametrize("volume", [None, 0.])
def test_missing_liquid_challenger_stops_close_without_blocking_sparse_history(volume):
    state, obs = frame(owned=False)
    item = state["assets"][str(KEY)]
    item.update(raw=1., closes=[None] * 128 + [1.] * 126, dollars=[25e6] * 15 + [5e6] * 5)
    q = obs.prices.equities["T0"]
    missing = dict(bars=(None,), raw_open=None, signal_open=None)
    if volume is not None:
        missing = dict(bars=(q.bars[0].model_copy(update=dict(volume=volume)),))
    obs.prices.equities["T0"] = q.model_copy(update=missing)
    with pytest.raises(PlanningRefused, match="liquid listing mark"):
        panel.roll(state, obs, capture())
    for change in (dict(raw=.99), dict(closes=[None] * 129 + [1.] * 125),
                   dict(dollars=[20e6] * 19 + [19_999_999.]), dict(dollars=[30e6] * 19 + [4_999_999.])):
        state["assets"][str(KEY)] = dict(item, **change)
        row = panel.roll(state, obs, capture()).assets[str(KEY)]
        assert row["closes"][-1] is None and row["dollars"][-1] == 0.
    state["prices"] = {"S0": 1.}
    with pytest.raises(ValueError):
        panel.roll(state, obs, capture())


def test_sold_security_still_has_an_unpaid_claim():
    state, obs = frame(owned=False)
    claim = v3_actions.Claim(security_id="S0", kind="dividend", source="retained", remaining=1,
                            amount=Decimal(3))
    book = state["books"][books.MAIN]
    book.book = book.book.model_copy(update={"claims": (claim,)})
    prior = observed(PRIOR, dividend(ex_date=str(PRIOR)))
    with pytest.raises(PlanningRefused) as conflict:
        panel.roll(state, obs, prior)
    assert conflict.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"


@pytest.mark.parametrize("dates", [dict(record_date="2027-01-07"), dict(record_date="2026-12-27"),
                                   dict(declaration_date=str(EX)), dict(record_date="not-a-date")])
def test_held_cash_rejects_impossible_chronology(dates):
    state, obs = frame()
    obs.actions = observed(DAY, dividend(ex_date=str(DAY), **dates))
    with pytest.raises(ValueError):
        panel.roll(state, obs, capture())


@pytest.mark.parametrize("kind,broad", [("ADR", "Depositary Receipt"), ("ADR", "Common Stock"), (None, None)])
def test_domestic_flag_cannot_override_dated_classification(kind, broad):
    state, obs = frame()
    obs.eligible[KEY].decision.kind = kind
    obs.eligible[KEY].decision.broad = broad
    obs.actions = observed(DAY, dividend(ex_date=str(DAY)))
    with pytest.raises(ValueError):
        panel.roll(state, obs, capture())


@pytest.mark.parametrize("action", [observed(DAY, dividend(foreign=True)),
                                    observed(DAY, dividend(), dividend(id=str(UUID(int=57)))),
                                    capture(spin_offs=[dict(id=str(UUID(int=52)), source_symbol="T0",
                                                           source_cusip=CODE, ex_date=str(EX), process_date=str(EX))])])
def test_unsupported_actions_warn_in_advance_and_hold_on_the_economic_date(action):
    state, obs = frame()
    obs.actions = action
    cross = panel.roll(state, obs, capture())
    assert notices.warnings(state, cross.unsupported) == {"AEGIS_ACTION_REVIEW": ["2026-12-29 T0"]}
    assert not cross.events
    state = following(state, obs, cross)
    with pytest.raises(ValueError):
        panel.roll(state, obs, action)


def test_no_issuer_or_cusip_inferred_from_a_ticker_or_matching_figi():
    state, obs = frame(owned=False)
    state["assets"] = {}
    state["identities"] = {str(UUID(int=4)): asset()}
    obs.actions = observed(DAY, dividend())
    cross = panel.roll(state, obs, capture())
    unknown = cross.assets[str(KEY)]
    assert unknown["issuer"] == "UNRESOLVED:" + str(KEY) and not unknown.get("cusip")
    assert unknown["closes"][:-1] == [None] * 253
    state = following(state, obs, cross)
    assert notices.warnings(state, {}) == {"AEGIS_ISSUER_UNRESOLVED": ["T0"]}
    unknown["closes"][-107:] = [100.] * 107
    assert notices.warnings(state, {})["AEGIS_ISSUER_NEAR_RANKING"] == ["T0"]


def test_missing_code_warns_then_blocks_the_held_payment():
    state, obs = frame()
    state["assets"][str(KEY)]["cusip"] = None
    obs.actions = observed(DAY, dividend())
    cross = panel.roll(state, obs, capture())
    assert notices.warnings(state, cross.unsupported) == {
        "AEGIS_CUSIP_MISSING": ["T0"], "AEGIS_ACTION_REVIEW": ["2026-12-29 T0"]}
    state = following(state, obs, cross)
    with pytest.raises(ValueError):
        panel.roll(state, obs, observed(DAY, dividend()))


def test_exact_reentry_restores_only_identity_without_reviving_prices():
    state, obs = frame(owned=False)
    state["assets"][str(KEY)]["scale"] = 4.
    entry = obs.eligible.pop(KEY)
    cross = panel.roll(state, obs, capture())
    saved = cross.identities[str(KEY)]
    assert set(saved) == {"ticker", "sid", "issuer", "figi", "cusip"} and not cross.assets
    state = following(state, obs, cross)
    obs.eligible[KEY] = entry
    result = panel.roll(state, obs, capture())
    fresh = result.assets[str(KEY)]
    assert all(fresh[k] == v for k, v in saved.items()) and not result.identities
    assert fresh["scale"] == 1. and fresh["closes"] == [None] * 253 + [50.]
    assert fresh["dollars"] == [0.] * 19 + [20e6]
    for field in ("ticker", "composite", "share_class"):
        part = entry.asset if field == "ticker" else entry.decision
        old = getattr(part, field)
        setattr(part, field, "changed")
        with pytest.raises(ValueError):
            panel.roll(state, obs, capture())
        setattr(part, field, old)


def test_monitoring_checkpoint_replays_with_the_original_warnings(tmp_path, launch):
    seed, obs = launch
    day = obs.receipt.session
    due = str(day + timedelta(days=6))
    obs.actions.groups.update(spin_offs=[dict(id=str(UUID(int=8)), source_symbol="T0", ex_date=due,
                                              process_date=due)])
    initial = first(tmp_path, launch)
    restored = restart(tmp_path, seed)
    assert initial.state["announcements"] == restored.state["announcements"]
    assert initial.state["input_warnings"] == restored.state["input_warnings"]
    assert restored.state["input_warnings"]["AEGIS_ACTION_REVIEW"] == [due + " T0"]
    assert restored.reading == initial.reading
