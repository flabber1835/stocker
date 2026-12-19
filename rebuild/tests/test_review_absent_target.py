"""A missing target is only irrelevant to an independently verified buyer mark."""

from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import postgres, rc1_action_index as actions, rc1_actions, rc1_history, rc1_reference
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from tools.reviewed_scope import PartyReview, reviewed_index
from test_qualify_cash_buyer import DAY, PRIOR, SEAL, receipt
from test_rc1_formation import D, DAYS, panel
from tools import qualify_cash_buyer as buyer, review_absent_target as target


def run(tmp_path, monkeypatch, fault=None, *, study=buyer.STUDY):
    monkeypatch.setattr(target.inputs, "now", lambda: datetime(2026, 12, 18, tzinfo=timezone.utc))
    data = panel()
    active = [s.asset for s in data.stocks.values()] if fault == "inventory" else []
    if active:
        data.stocks.pop(str(UUID(int=2)))
    monkeypatch.setattr(target.inputs, "directory", lambda *args, **kwargs: active)
    key = str(UUID(int=1))
    row = dict(id=str(UUID(int=901)), acquiree_symbol="OLD", acquiree_cusip="037833100",
               acquirer_symbol="A1", acquirer_cusip="594918104", rate=D("45"),
               effective_date=str(DAY), process_date=str(DAY), payable_date=str(DAY))
    removal = dict(symbol="OLD", cusip="037833100", id=str(UUID(int=902)), process_date=str(DAY))
    body = dict(id=str(UUID(int=810)), symbol="OLD", exchange="NASDAQ", status="inactive")
    body["class"] = "us_equity"
    lookup = dict(schema="asset-link-1", origin="https://paper-api.alpaca.markets",
                  study=SEAL, path="/v2/assets/037833100", received="2026-12-16T00:00:00+00:00",
                  response=body)
    groups = dict(cash_mergers=[row], worthless_removals=[removal])
    other = dict(id=str(UUID(int=903)), process_date=str(PRIOR))
    if fault == "alias":
        groups["name_changes"] = [dict(other, old_symbol="X", old_cusip="037833100",
                                        new_symbol="A2", new_cusip="02079K305")]
    elif fault == "nested":
        groups["reorganizations"] = [dict(other, symbol="X", effective_date=str(PRIOR),
                                           stock_movements=[dict(symbol="OLD")])]
    elif fault == "terms":
        removal["rate"] = D(1)
    elif fault == "second":
        groups["worthless_removals"].append(dict(removal, **other))
    elif fault in {"present", "inventory"}:
        body["id"] = str(UUID(int=2))
    elif fault == "active":
        body["status"] = "active"
    elif fault == "misdated":
        lookup["received"] = "2026-01-01T00:00:00+00:00"
    elif fault == "saved":
        client = Mock()
        client.request.return_value = dict(body, id=str(UUID(int=2)))
        (tmp_path / "reference").mkdir()
        reader = rc1_reference.Reader(tmp_path / "reference", DAY, object(), client)
        reader.read(lookup["origin"], lookup["path"], None)
    elif fault == "unknown":
        groups["cash_mergers"].append(dict(other, acquiree_symbol="ACME", effective_date=str(PRIOR)))
    data.boundaries.update(rc1_history.action_index(groups))
    capture = rc1_actions.Capture(*action_window(DAYS[0], DAYS[-1]), groups)
    index = actions.build(groups)
    side = tmp_path / "extra"
    proof = receipt(side, SEAL, row, data.stocks[key].asset)[row["id"]]
    fp = rc1_actions.fingerprint("cash_mergers", row)
    review = dict(study=SEAL, decision="completed-cash-merger-absent-target-v1", target=lookup,
                  closing_sources=["https://exchange.example/close", "https://issuer.example/merger"],
                  merger=fp, removal=rc1_actions.fingerprint("worthless_removals", removal),
                  last_trade=str(PRIOR), closed=str(DAY), cash="45")
    if fault == "cash":
        review["cash"] = "46"
    approval = sha256(postgres.canonical_json(review)).hexdigest()
    if fault == "changed":
        review["closing_sources"].reverse()
    approved = target.prepare(tmp_path, data, capture, index, seal=SEAL, sidecar=side, proof=proof,
                              review=review, approval=approval, study=study)
    assert approved == {(DAY, key): fp} and not data.continuing
    with pytest.raises(PlanningRefused):
        buyer._scope(index, row, DAY, PRIOR, fp, ())
    assert index.events == actions.build(groups).events


def test_only_buyer_view_changes(tmp_path, monkeypatch):
    run(tmp_path, monkeypatch)


def test_early_target_review_requires_explicit_new_study(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "DAY", DAYS[285])
    monkeypatch.setitem(globals(), "PRIOR", DAYS[284])
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    with pytest.raises(PlanningRefused):
        run(tmp_path / "old", monkeypatch)
    run(tmp_path / "new", monkeypatch, study=buyer.ORIGIN_STUDY)


@pytest.mark.parametrize("fault", ["alias", "nested", "terms", "second", "present", "active",
                                   "inventory", "misdated", "saved", "unknown", "cash", "changed"])
def test_unproven_or_conflicting_target(tmp_path, monkeypatch, fault):
    with pytest.raises(PlanningRefused):
        run(tmp_path, monkeypatch, fault)


@pytest.mark.parametrize("fault", [None, "wrong_event", "date", "drop", "source", "unknown", "missing"])
def test_only_documented_missing_parties_can_change(fault):
    row = dict(id=str(UUID(int=904)), acquiree_symbol="OLD", process_date=str(DAY), effective_date=str(DAY))
    capture = rc1_actions.Capture(*action_window(DAYS[0], DAY), dict(cash_mergers=[row]))
    old, = actions.build(capture.groups).events
    party = PartyReview(name="Fund closure", disposition="other" if fault == "unknown" else "liquidation",
                        source=" " if fault == "source" else "https://issuer.example/notice")
    event = replace(old, participants=(*old.participants, party), incomplete=False)
    if fault == "wrong_event":
        event = replace(event, identifier=UUID(int=905))
    elif fault == "date":
        event = replace(event, effective_date=PRIOR)
    elif fault == "drop":
        event = replace(event, participants=(party,))
    view = actions.Index(() if fault == "missing" else (event,))
    if fault:
        with pytest.raises(PlanningRefused):
            reviewed_index(capture, view)
    else:
        checked = reviewed_index(capture, view)
        checked.require_complete_roles(DAY)
        assert checked.related(DAY, "OLD", "037833100") == (event,)
        assert actions.build(capture.groups).events[0].incomplete
