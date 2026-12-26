"""A native retained observation, mature Testudo close and separate PAPER journal."""

from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import psycopg
import pytest

from stocker_batch import execution, paper_coordination, paper_morning, paper_orders, postgres
from stocker_batch import rc1_collect, testudo, testudo_engine, testudo_evidence, testudo_roll, testudo_source, v3_broker
from stocker_batch.planning import closing_calendar
from test_figi_cache import journal
from test_rc1_admission import reference
from test_testudo import epoch_panel
from test_testudo_account import Offline
from test_testudo_collection import history_for
from test_testudo_daily import snapshot
from test_testudo_restore import observe, _INVENTORY, _VERIFY
from test_testudo_roll import start


@pytest.fixture
def mature(monkeypatch):
    data = epoch_panel(monkeypatch)
    return data, list(testudo.sessions(data))[-3:]


@pytest.fixture
def history(mature):
    data, frames = mature
    return history_for(data, snapshot(frames[1]), snapshot(frames[2]))


@pytest.fixture
def frames(mature):
    return mature[1]


def test_collected_close_to_verified_opening(start, history, journal, disposable_databases, monkeypatch):
    init, _, expected, path, *_ = start
    day, opening = expected.signals.session, expected.decision.next_open
    root = path.parents[1]
    shadow, paper = disposable_databases(), disposable_databases()
    with psycopg.connect(paper) as db:
        postgres.initialize(db)
        execution.initialize(db)
        paper_coordination.initialize(db)
    with psycopg.connect(journal, autocommit=True) as collector:
        rc1_collect.initialize(collector)
        monkeypatch.setattr(rc1_collect, "inventory", _INVENTORY)
        monkeypatch.setattr(testudo_roll.rc1_daily, "verified_receipt", _VERIFY)
        observe(journal, root, history[3], monkeypatch)
        collector.read_only = True
        with psycopg.connect(shadow, autocommit=True) as db:
            keys = init(db)
            testudo_evidence.initialize(db)
            testudo_evidence.append(db, collector, root, day, receipt_sha256=sha256(path.read_bytes()).hexdigest())
            assert testudo_roll.advance(db, None, root, due=day, **keys) == day
            saved = testudo_roll.read(db, **keys)
            assert saved.tip.state == expected
    pin = testudo_source.Source(shadow, **keys, tip=saved.tip.key, account=Offline.account_id, bill=UUID(int=991))
    with testudo_source.locked(pin, opening) as close:
        assets = {m.symbol: m.asset_id for m in close.marks.values()}
    broker = Offline(opening, assets, price=100, interrupt=None)
    broker.cash, broker.last_equity = Decimal("124999.68"), "124999.68"
    cal = closing_calendar(opening)
    now = cal.session_open(opening).to_pydatetime() + timedelta(minutes=2)
    broker.timestamp = now.isoformat()
    request = broker.request

    def respond(route, **kwargs):
        result = request(route, **kwargs)
        if route == "/v2/clock":
            result["next_close"] = cal.session_close(opening).isoformat()
        return result

    monkeypatch.setattr(broker, "request", respond)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    monkeypatch.setattr(paper_orders, "client_from_environment", lambda: broker)
    monkeypatch.setattr(v3_broker, "observe", lambda *_a, **_k: broker.snapshot())
    reference(monkeypatch, assets, now)
    mandate = testudo_engine.Mandate(pin, journal, opening, opening)

    def run():
        return paper_orders.run_paper_session(paper, testudo_engine.opening, mandate, lambda _: mandate,
                                              supervised=True, wait_for_lock=False)

    assert run()["status"] == "verified"
    assert len(broker.accepted) == 20 and broker.cash >= 0
    assert run() == {"status": "existing"} and len(broker.accepted) == 20
    with psycopg.connect(shadow) as db:
        assert testudo_roll.read(db, **keys) == saved
