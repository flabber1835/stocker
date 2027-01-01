"""Held cash formation against a synthetic HTTPS boundary. No credentials or external requests."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import json

import pytest

from aegis_ira import observer, opening
from test_ira_observer import DUMMY, ID, NUMBER, SNAPSHOT, snapshot, wire
from test_ira_sizing import model


def _ms(day, hour, minute):
    return int(datetime(2026, 11, day, hour, minute, tzinfo=timezone.utc).timestamp() * 1000)


BEGIN = _ms(27, 14, 32)
END = _ms(27, 14, 45)
MANDATORY = ["emergency_hold", "authority", "settlement", "reconciliation", "broker_clock", "quotes"]


def _setup(wire, monkeypatch, *, target=.375, source="independent", full=False, cash="10000", power=None,
           stamp=BEGIN, swap=False):
    value = dict(model(target, full=full, swap=swap), source=source)
    initial = snapshot()
    initial[0].update(cash=cash, buying_power=power if power is not None else cash, equity=cash,
                      pending_reg_taf_fees="0", intraday_adjustments="0", account_type="ira", ira_type="roth")
    assets = [dict(row, status="active", tradable=True, fractionable=True, **{"class": "us_equity"})
              for row in value["assets"]]
    wire.rows = initial + assets + deepcopy(initial)
    wire.expected = SNAPSHOT + ["/v2/assets/" + row["id"] for row in assets] + SNAPSHOT
    monkeypatch.setattr(observer, "time_ns", lambda: stamp * 1_000_000)
    return value


def _observe(value):
    report = opening.observe(DUMMY, NUMBER, value)
    assert report.keys() == {"version", "result", "reason", "held", "trading", "bound", "identity", "roth",
                             "obligations", "funding", "positions", "orders", "assets", "window", "legs", "blockers"}
    assert report["version"] == 1 and report["held"] is True
    assert report["trading"] is report["bound"] is False
    assert report["blockers"][:len(MANDATORY)] == MANDATORY
    text = json.dumps(report)
    assert len(text) < 8192 and all(v not in text for v in (NUMBER, ID, *DUMMY.values(), "PRIVATE", "10000"))
    if report["result"] == "blocked":
        assert not report["legs"] and report["reason"] != "none" and "observation" in report["blockers"]
    else:
        assert report["reason"] == "none" and report["funding"] == report["result"] == "illustrated"
        assert 1 <= len(report["legs"]) <= 21 and "observation" not in report["blockers"]
    return report


@pytest.mark.parametrize("cash,power", [("10000.999", "10000.009"), ("10000.009", "10000.999")])
def test_exact_cash_formation_preserves_priority_symbols_headroom_and_unused_cash(wire, monkeypatch, cash, power):
    value = _setup(wire, monkeypatch, cash=cash, power=power)
    original = deepcopy(value)
    with localcontext() as ctx:
        ctx.prec = 5
        report = _observe(value)
    assert report["legs"] == [
        dict(value["assets"][i], notional=amount)
        for i, amount in [(2, "186.50"), (0, "374.00"), (1, "749.00"), (3, "6249.00")]
    ]
    assert value == original and not wire.rows
    assert report["window"] == "inside" and report["blockers"] == MANDATORY
    assert report["identity"] is True and report["roth"] == "broker" and report["obligations"] == "clear"
    assert report["positions"] == report["orders"] == 0 and report["assets"] == 4


@pytest.mark.parametrize("source", ["seed", "replay"])
def test_no_false_confirmation_from_replay_or_incomplete_broker_fields(wire, monkeypatch, source):
    value = _setup(wire, monkeypatch, source=source, stamp=BEGIN - 1)
    for index in (0, -4):
        del wire.rows[index]["pending_reg_taf_fees"]
        del wire.rows[index]["ira_type"]
    report = _observe(value)
    assert report["blockers"] == [*MANDATORY, "independent_close", "roth", "obligations", "window"]
    assert report["roth"] == "owner" and report["obligations"] == "unknown"


@pytest.mark.parametrize("target,cash,expected", [(0., "2", ["BIL"]), (1., "10000", ["DDD", "AAA", "BBB"])])
def test_zero_and_full_exposure_do_not_add_unwanted_legs(wire, monkeypatch, target, cash, expected):
    report = _observe(_setup(wire, monkeypatch, target=target, cash=cash))
    assert [leg["symbol"] for leg in report["legs"]] == expected
    if target == 0:
        assert report["legs"][0]["notional"] == "1.00"
    assert not wire.rows


@pytest.mark.parametrize("stamp,window", [
    (_ms(26, 14, 33), "before"), (BEGIN - 1, "before"), (BEGIN, "inside"), (END - 1, "inside"),
    (END, "after"), (_ms(27, 18, 45) - 1, "after"),
])
def test_thanksgiving_and_short_session_boundaries(wire, monkeypatch, stamp, window):
    report = _observe(_setup(wire, monkeypatch, stamp=stamp))
    assert report["window"] == window and ("window" in report["blockers"]) == (window != "inside")


@pytest.mark.parametrize("stamp", [_ms(25, 21, 45) - 1, _ms(27, 18, 45)])
def test_future_or_stale_calendar_cannot_start_an_observation(wire, monkeypatch, stamp):
    report = _observe(_setup(wire, monkeypatch, stamp=stamp))
    assert report["reason"] == "stale" and not wire.paths


def test_expiration_during_last_request_discards_every_leg(wire, monkeypatch):
    value = _setup(wire, monkeypatch)

    def expire():
        if len(wire.rows) == 1:
            monkeypatch.setattr(observer, "time_ns", lambda: value["deadline"] * 1_000_000)

    wire.after_read = expire
    assert _observe(value)["reason"] == "stale" and not wire.rows


@pytest.mark.parametrize("bad", [dict(source="paper"), dict(emergency_hold=False), dict(blocked=True),
                                 dict(target="2"), dict(nav="2.00"), dict(lineage="0" * 64)])
def test_invalid_model_precedes_broker_access(wire, monkeypatch, bad):
    value = _setup(wire, monkeypatch)
    report = _observe(dict(value, **bad))
    assert report["result"] == "blocked" and not wire.paths


def test_refusal_preserves_independent_source_and_reports_unexplained_balances(wire, monkeypatch):
    value = _setup(wire, monkeypatch)
    blocked = opening.observe({}, NUMBER, value)
    assert blocked["reason"] == "input" and not wire.paths and "independent_close" not in blocked["blockers"]
    wire.rows[0]["equity"] = "9999.00"
    report = _observe(value)
    assert report["reason"] == "obligations" and report["obligations"] == "unknown"
    assert "obligations" in report["blockers"]


@pytest.mark.parametrize("index,change,reason", [
    (0, dict(account_number="PRIVATE"), "identity"), (0, dict(ira_type="traditional"), "subtype"),
    (0, dict(multiplier="2"), "restriction"), (1, dict(suspend_trade=True), "configuration"),
    (0, dict(pending_transfer_out=".01"), "response"), (0, dict(accrued_fees="0.01"), "obligations"),
    (4, dict(fractionable=False), "asset"), (5, dict(symbol="PRIVATE"), "asset"),
    (6, dict(id=ID), "asset"), (-4, dict(cash="9999"), "changed"), (-1, [{}], "changed"),
    (-2, [{}], "changed"), (3, [{}] * 500, "incomplete"),
])
def test_complete_snapshot_and_unchanged_identity_required(wire, monkeypatch, index, change, reason):
    value = _setup(wire, monkeypatch)
    if isinstance(change, list):
        wire.rows[index] = change
    else:
        wire.rows[index].update(change)
    report = _observe(value)
    assert report["reason"] == reason
    if reason == "identity":
        assert len(wire.paths) == 1
    assert report["identity"] is False and report["roth"] == "unknown"


@pytest.mark.parametrize("index", [1, 2, 3, 4, 5, 9, 10, 11, 12])
@pytest.mark.parametrize("headers,reason", [
    ({"Date": "Thu, 31 Jan 2019 00:00:00 GMT"}, "stale"), ({"X-Next-Page-Token": "x"}, "response"),
    ({"Link": "more"}, "response"), ({"Content-Range": "items 0-0/2"}, "response"),
])
def test_partial_or_stale_200_cannot_qualify_reader(wire, monkeypatch, index, headers, reason):
    value = _setup(wire, monkeypatch)
    wire.per_request[index] = headers
    report = _observe(value)
    assert not report["identity"] and report["reason"] == reason
    assert len(wire.paths) == index


@pytest.mark.parametrize("index", [8, 9, 10, 11])
def test_interrupted_second_pass_cannot_qualify(wire, monkeypatch, index):
    value = _setup(wire, monkeypatch)
    wire.rows[index] = None
    report = _observe(value)
    assert report["identity"] is False and report["roth"] == "unknown"
    assert not report["legs"]


@pytest.mark.parametrize("index,reason", [(2, "positions"), (3, "orders")])
@pytest.mark.parametrize("stable", [True, False])
def test_known_inventory_can_only_identify_a_stable_account(wire, monkeypatch, index, reason, stable):
    value = _setup(wire, monkeypatch)
    wire.expected = SNAPSHOT * 2
    del wire.rows[4:-4]
    wire.rows[index] = [{"id": "same"}]
    wire.rows[index + 4] = [{"id": "same" if stable else "other"}]
    report = _observe(value)
    assert report["identity"] is stable and not report["legs"] and not report["assets"]
    assert report["reason"] == (reason if stable else "changed")
    assert not wire.rows


def test_stable_unfunded_account_preserves_unverified_obligations(wire, monkeypatch):
    value = _setup(wire, monkeypatch, cash="0")
    for index in (0, -4):
        del wire.rows[index]["pending_transfer_in"]
    report = _observe(value)
    assert report["identity"] is True and report["obligations"] == "unknown"
    assert report["funding"] == "unfunded" and not report["legs"]


@pytest.mark.parametrize("fields", [dict(account_type="cash"), dict(account_sub_type="roth"), dict(ira_type=None)])
def test_conflicting_or_ambiguous_subtype_never_arms_the_session_reader(wire, monkeypatch, fields):
    value = _setup(wire, monkeypatch)
    wire.rows[0].update(fields)
    report = _observe(value)
    assert report["identity"] is False and report["roth"] == "unknown" and report["reason"] == "subtype"
    assert len(wire.paths) == 1


def test_cash_and_power_must_agree_before_rounding(wire, monkeypatch):
    report = _observe(_setup(wire, monkeypatch, power="9998.9999"))
    assert "cash_power" in report["blockers"] and report["reason"] == "funding"


@pytest.mark.parametrize("target,swap,amounts", [
    (1., False, ["99.00", "198.99"]),
    (1., True, ["98.99", "199.00"]),
    (.5, True, ["49.00", "99.00", "148.99"]),
])
def test_full_cash_preview_trims_last_symbol_or_bill_without_reordering(wire, monkeypatch, target, swap, amounts):
    value = _setup(wire, monkeypatch, cash="300", target=target, full=True, swap=swap)
    original = deepcopy(value)
    report = _observe(value)
    assert report["legs"] == [dict(original["assets"][i], notional=amount) for i, amount in enumerate(amounts)]
    assert value == original and not wire.rows


@pytest.mark.parametrize("kwargs,status", [
    (dict(cash="0"), "unfunded"), (dict(cash="1.99", target=0.), "insufficient"),
    (dict(cash="6", target=1., full=True, swap=True), "insufficient"),
    (dict(target=.999999999999), "insufficient"),
])
def test_no_partial_group_or_missing_rounding_reserve(wire, monkeypatch, kwargs, status):
    report = _observe(_setup(wire, monkeypatch, **kwargs))
    assert report["funding"] == status and report["reason"] == "funding"


@pytest.mark.parametrize("fault", ["clipped", "omitted", "headroom", "obligation"])
def test_adverse_allocator_results_never_escape(wire, monkeypatch, fault):
    allocate = opening.guard.funding.allocate

    def alter(*a, **kw):
        first, *rest = allocate(*a, **kw)
        if fault == "omitted":
            return tuple(rest)
        changes = dict(clipped=dict(status="clipped"), headroom=dict(notional=first.budget),
                       obligation=dict(obligation_if_filled=Decimal(1)))
        return replace(first, **changes[fault]), *rest

    monkeypatch.setattr(opening.guard.funding, "allocate", alter)
    assert _observe(_setup(wire, monkeypatch))["reason"] == "funding"


@pytest.mark.parametrize("name", ["opening_window", "check_exposure", "funded_group"])
def test_common_guard_vetoes_cannot_be_bypassed(wire, monkeypatch, name):
    def hold(*args, **kwargs):
        raise opening.guard._Hold("blocked")

    monkeypatch.setattr(opening.guard, name, hold)
    report = _observe(_setup(wire, monkeypatch))
    assert report["result"] == "blocked" and not report["legs"]
    if name == "opening_window":
        assert not wire.paths


def test_full_observed_balances_and_fractional_cent_reserve_reach_common_funding_guard(wire, monkeypatch):
    allocate = opening.guard.funding.allocate
    calls = []

    def checked(gross, slots, **kwargs):
        calls.append((list(gross), slots, kwargs))
        return allocate(gross, slots, **kwargs)

    monkeypatch.setattr(opening.guard.funding, "allocate", checked)
    value = _setup(wire, monkeypatch, cash="10000.999", power="10000.009")
    assert _observe(value)["result"] == "illustrated"
    assert calls == [(["D", "A", "B", "SENTINEL:BIL"], {"D": 3},
                      dict(account_cash=Decimal("10000.999"), buying_power=Decimal("10000.009"),
                           pending_credit=Decimal(0), reserved_debit=Decimal("1.019")))]
