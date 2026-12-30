"""Synthetic evidence and funding only. No credentials, network, disk or broker."""

from decimal import Decimal as D, localcontext
from uuid import UUID

import pytest
from pydantic import ValidationError

from tools import aegis_ira_rehearsal as sim


def test_disconnected_ira_rehearsal():
    assert sim.rehearse() == {
        "cash_formation": "covered", "idle": "idle", "equities_to_bil": "covered",
        "bil_to_equities": "covered", "unsettled_default": "defer_group",
        "reuse_confirmed": "covered", "delayed_power": "funds_unknown",
        "unknown_submission": "reconcile", "missing_permission": "restriction",
        "unverified_settlement": "funds_unknown", "wrong_account": "identity",
        "unposted_credit": "defer_group", "one_cent_short": "defer_group",
    }


@pytest.mark.parametrize(("change", "reason"), [
    ({"account": UUID(int=7)}, "identity"), ({"kind": "unknown"}, "identity"),
    ({"kind": "other"}, "identity"), ({"active_usd_unrestricted": False}, "restriction"),
    ({"all_assets_eligible": False}, "restriction"), ({"multiplier": D(2)}, "restriction"),
    ({"existing_positions": 1}, "starting_book"), ({"open_orders": 1}, "reconcile"),
    ({"prior_result": "partial"}, "reconcile"), ({"prior_result": "reconciled"}, "reconcile"),
    ({"posted_unsettled_sales": D(3)}, "starting_book"),
    ({"capital_limit": D("1.99")}, "capital_limit"),
    ({"power": D("9999.09")}, "funds_unknown"), ({"settled": D("10000.11")}, "inconsistent"),
])
def test_block_formation_before_allocation(change, reason, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Reached allocation on invalid formation")

    monkeypatch.setattr(sim.funding, "allocate", unexpected)
    assert sim.assess(sim.example(**change), (D(2),), D(0), formation=True) == reason


@pytest.mark.parametrize("change", [
    {"multiplier": 1.0}, {"cash": D(-1)}, {"settled": D("0.001")}, {"power": D("NaN")},
    {"reuse_confirmed": 1}, {"api_key": None}, {"open_orders": False}, {"commitments": D("-0.01")},
])
def test_reject_inexact_or_extra_evidence(change):
    with pytest.raises(ValidationError):
        sim.example(**change)


def test_rotation_posting_boundary():
    def group(sales, use=False, **kw):
        evidence = sim.example(prior_result="reconciled", settled=D(20), posted_unsettled_sales=D(sales),
                               reuse_confirmed=use, **kw)
        return sim.assess(evidence, (D(20),), D(80), formation=False)

    with localcontext() as ctx:
        ctx.prec = 3
        assert group("80.01") == "defer_group"
        assert group("80.00", True) == "defer_group"
        assert group("80.01", True) == "covered"
        assert group("80.01", True, commitments=D("0.01")) == "defer_group"
        assert group("10000.10", True) == "inconsistent"
        assert group("80.01", True, open_orders=1) == "reconcile"


def test_minimum_and_partial_funding():
    fresh = sim.example(kind="roth")
    assert sim.assess(fresh, (D("1.99"),), D(0), formation=True) == "defer_group"
    assert sim.assess(fresh, (D(2),), D(0), formation=True) == "covered"
    assert sim.assess(fresh, (D(2),)*21, D(0), formation=True) == "budget"
    for invalid in (None, "2", 2.0, D("-0.1"), D("0.001"), D("Infinity")):
        assert sim.assess(fresh, (invalid,), D(2), formation=True) == "budget"
    clipped = sim.example(cash=D(400), power=D(400), settled=D(400))
    assert sim.assess(clipped, (D(500),), D(0), formation=True) == "defer_group"
