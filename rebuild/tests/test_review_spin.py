"""The held spin-off study qualifies evidence without touching the book or the panel."""

from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import postgres, rc1_action_index, rc1_actions, rc1_history, rc1_reference
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_figi import asset
from test_rc1_formation import DAYS, D, panel
from tools import review_spin as spin


DAY, RECORD = DAYS[-2], DAYS[-12]
SEAL = "a" * 64
PARENT, CHILD = str(UUID(int=1)), str(UUID(int=2))


def pin(review):
    return sha256(postgres.canonical_json(review)).hexdigest()


@pytest.fixture
def case(monkeypatch, tmp_path):
    monkeypatch.setattr(spin, "now", lambda: datetime(2026, 12, 16, tzinfo=timezone.utc))
    data = panel()
    stock = data.stocks.pop(CHILD)
    child = replace(stock, first=DAY, bars=(None,) * (len(DAYS) - 2) + (stock.bars[-2], None),
                    opens={DAY: (D("27"), D("27"))})
    row = dict(id=str(UUID(int=99)), source_symbol="A1", new_symbol="A2", source_rate=D(1),
               new_rate=D("0.5"), source_cusip="594918104", new_cusip="037833100",
               ex_date=str(DAY), record_date=str(RECORD), process_date=str(DAY),
               payable_date=str(DAY), due_bill_redemption_date=str(DAY))

    def lookup(code, i):
        return dict(schema="asset-link-1", origin="https://paper-api.alpaca.markets",
                    path="/v2/assets/" + code, study=SEAL, received=f"{DAY}T22:00:00+00:00",
                    response=asset(f"A{i}", i))

    review = dict(study=SEAL, day=str(DAY), record_date=str(RECORD), ratio="0.5",
                  fingerprint=rc1_actions.fingerprint("spin_offs", row),
                  issuer_url="https://issuer.example/distribution",
                  statement="One freely tradable child for two parent shares held through the prior close.",
                  entitlement="unconditional-prior-close", residual="research-net-open-0.999",
                  source_lookup=lookup(row["source_cusip"], 1), new_lookup=lookup(row["new_cusip"], 2),
                  child_prices=dict(raw_open="27", signal_open="27", raw_close="524",
                                    signal_close="524.0", volume="1000000.0"))
    groups = {"spin_offs": [row]}
    data.boundaries.update(rc1_history.action_index(groups))
    data.continuing[DAY, PARENT] = review["fingerprint"]
    return dict(root=tmp_path, panel=data, capture=rc1_actions.Capture(*action_window(DAYS[0], DAYS[-1]), groups),
                review=review, seal=SEAL, approval=pin(review), index=rc1_action_index.build(groups), child=child)


def test_isolated_quote_and_explicit_net_only_on_fraction(case):
    plan = spin.prepare(**case)
    assert plan == spin.prepare(**case)
    assert (plan.day, plan.parent, plan.fingerprints) == (DAY, PARENT, (case["review"]["fingerprint"],))
    event, = plan.spins
    assert (event.security_id, event.child, event.ratio, event.residual_price) == (
        PARENT, CHILD, D("0.5"), D("26.973"))
    assert dict(plan.quotes)[CHILD].raw_open == 27
    assert CHILD not in case["panel"].stocks and case["panel"].histories(len(DAYS) - 2)[PARENT].bars[-1] is None


@pytest.mark.parametrize("field", ["seal", "approval", "statement", "time", "future", "path", "lookup", "error",
                                    "absent", "changed", "residual",
                                    "basis", "opening", "cut", "panel", "quote", "scope", "prices"])
def test_missing_changed_or_contradictory_evidence(case, field):
    data, review = case["panel"], case["review"]
    parent = data.stocks[PARENT]
    if field in ("seal", "approval"):
        case[field] = "b" * 64
    elif field == "statement":
        review["statement"] += " Changed."
    elif field == "time":
        review["new_lookup"]["received"] = f"{DAY}T14:00:00+00:00"
    elif field == "future":
        review["source_lookup"]["received"] = "2027-01-02T22:00:00+00:00"
    elif field == "absent":
        data.continuing.clear()
    elif field == "changed":
        data.continuing[DAY, PARENT] = "f" * 64
    elif field == "residual":
        review["residual"] = "gross-open"
    elif field == "path":
        review["source_lookup"]["path"] = review["new_lookup"]["path"]
    elif field == "lookup":
        review["new_lookup"]["response"]["id"] = PARENT
    elif field == "error":
        review["source_lookup"]["response"]["errors"] = []
    elif field == "basis":
        moved = parent.bars[-3].model_copy(update={"signal_close": 500.})
        data.stocks[PARENT] = replace(parent, bars=(*parent.bars[:-3], moved, *parent.bars[-2:]))
    elif field == "opening":
        parent.opens[DAY] = (D(200), D(201))
    elif field == "cut":
        data.boundaries.pop("A2")
    elif field == "panel":
        data.stocks[CHILD] = case["child"]
    elif field == "quote":
        case["child"].opens[DAY] = (D(26), D(26))
    elif field == "scope":
        case["capture"] = replace(case["capture"], start=DAYS[0])
    elif field == "prices":
        review["child_prices"]["volume"] = "900000.0"
    if field not in ("approval", "statement"):
        case["approval"] = pin(review)
    with pytest.raises(PlanningRefused):
        spin.prepare(**case)


def test_copied_fingerprint_cannot_mask_a_changed_participant(case):
    event, = case["index"].events
    swapped = replace(event, participants=event.participants[::-1])
    case["index"] = rc1_action_index.Index((swapped,))
    with pytest.raises(PlanningRefused):
        spin.prepare(**case)


@pytest.mark.parametrize("folder,role", [("event-links", "source_lookup"), ("reference", "new_lookup")])
def test_neither_cusip_lookup_can_override_conflicting_saved_evidence(case, monkeypatch, folder, role):
    monkeypatch.setattr(rc1_reference, "sleep", lambda _: None)
    path = case["root"] / folder
    path.mkdir()
    link = case["review"][role]
    client = Mock()
    client.request.return_value = dict(link["response"], id=str(UUID(int=1234)))
    reader = rc1_reference.Reader(path, DAYS[-1], object(), client)
    reader.read(link["origin"], link["path"], None)
    with pytest.raises(PlanningRefused):
        spin.prepare(**case)


@pytest.mark.parametrize("change", [
    {"ex_date": str(RECORD)}, {"payable_date": str(RECORD)}, {"process_date": str(RECORD)},
    {"record_date": str(DAY)}, {"due_bill_redemption_date": None}, {"due_bill_on_date": str(RECORD)},
    {"new_rate": D("0.49999999999999999999")}, {"new_rate": True}, {"source_rate": D(-1)},
])
def test_repinning_cannot_change_approved_terms(case, change):
    groups, review = case["capture"].groups, case["review"]
    row, = groups["spin_offs"]
    row.update(change)
    review["fingerprint"] = rc1_actions.fingerprint("spin_offs", row)
    case["panel"].continuing[DAY, PARENT] = review["fingerprint"]
    case["panel"].boundaries.update(rc1_history.action_index(groups))
    case.update(index=rc1_action_index.build(groups), approval=pin(review))
    with pytest.raises(PlanningRefused):
        spin.prepare(**case)


@pytest.mark.parametrize("conflict", ["second", "nested", "unknown", "alias", "omitted"])
def test_check_every_party_and_never_drop_events(case, conflict):
    groups = case["capture"].groups
    other = dict(id=str(UUID(int=101)), process_date=str(DAY))
    if conflict == "second":
        groups["spin_offs"].append(dict(groups["spin_offs"][0], **other, new_symbol="OTHER"))
    elif conflict == "nested":
        groups["reorganizations"] = [dict(other, effective_date=str(DAY), symbol="OUT",
                                          stock_movements=[dict(cusip="037833100")])]
    elif conflict == "unknown":
        groups["cash_mergers"] = [dict(other, effective_date=str(DAY), acquiree_symbol="OUT")]
    else:
        groups["name_changes"] = [dict(other, old_symbol="OUT", new_symbol="A1")]
    if conflict != "omitted":
        case["index"] = rc1_action_index.build(groups)
    with pytest.raises(PlanningRefused):
        spin.prepare(**case)
