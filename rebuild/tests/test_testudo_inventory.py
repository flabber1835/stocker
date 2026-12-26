from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import testudo_inventory as inventory
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.testudo_scaling import Mark
from test_rc1_approval import OPEN, journal
from test_rc1_opening_cash import postings
from test_testudo_account import ASSETS, PIN, client, record

PINS = dict(PIN, origin="a"*64, candidate="b"*64, parent="c"*64)


def observe(db, broker, **overrides):
    marks = {s: Mark(session=broker.session - timedelta(days=1), symbol=s, asset_id=key, raw_close=Decimal(100))
             for s, key in ASSETS.items()}
    return inventory.observe(db, broker, broker.session, marks, **(PINS | overrides))


def test_empty_open_requires_bound_cash_and_correct_bill(journal, client):
    with pytest.raises(PaperReadBlocked):
        observe(journal, client)
    client.cash, client.held = Decimal(2000), {}
    assert observe(journal, client).prior_exposure is None
    for field in ("expected_account", "expected_bill"):
        with pytest.raises(PaperReadBlocked):
            observe(journal, client, **{field: UUID(int=999)})
    client.multiplier = "2"
    with pytest.raises(PaperReadBlocked):
        observe(journal, client)
    assert not client.accepted


def test_unscoped_approval_cannot_create_testudo_history(journal, client, monkeypatch):
    with pytest.raises(PaperReadBlocked, match="TESTUDO_EXECUTION_HELD"):
        record(journal, client, monkeypatch, source=dict(testudo_origin=PINS["origin"],
               testudo_candidate=PINS["candidate"], request_id=PINS["parent"]))
    assert inventory.coord.find_session_approval(journal, client.account_id, client.session) is None
    assert not client.accepted


def test_first_observation_cannot_discard_a_transient_credit(journal, client, monkeypatch):
    client.cash, client.held = Decimal(2000), {}
    original = inventory.v3_broker.observe
    first = [True]

    def transient(*args, **kwargs):
        seen = original(*args, **kwargs)
        if first:
            first.pop()
            return replace(seen, activity=inventory.v3_broker.capture(OPEN, postings(OPEN)))
        return seen

    monkeypatch.setattr(inventory.v3_broker, "observe", transient)
    with pytest.raises(PaperReadBlocked, match="TESTUDO_OPENING_INVENTORY_UNPROVEN"):
        observe(journal, client)
    assert not client.accepted
