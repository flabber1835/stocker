"""Close from isolated Testudo observations with the collector and file source absent."""

from hashlib import sha256
from types import SimpleNamespace

import psycopg
import pytest

from stocker_batch import rc1_collect, rc1_daily, testudo_evidence, testudo_roll as roll
from stocker_batch.planning import PlanningRefused
from test_figi_cache import journal
from test_testudo_collection import history
from test_testudo_daily import frames
from test_testudo_restore import observe
from test_testudo_roll import start


_INVENTORY = rc1_collect.inventory


def test_replay_from_local_observation_only(start, history, journal, disposable_databases, tmp_path, monkeypatch):
    init, prior, expected, path, *_ = start
    day = expected.signals.session
    root = path.parents[1]
    with psycopg.connect(journal, autocommit=True) as collector:
        rc1_collect.initialize(collector)
    monkeypatch.setattr(rc1_collect, "inventory", _INVENTORY)
    observe(journal, root, history[3], monkeypatch)
    shadow = disposable_databases()
    with psycopg.connect(shadow, autocommit=True) as db:
        keys = init(db)
        testudo_evidence.initialize(db)
        raw = path.read_bytes()
        with psycopg.connect(journal, autocommit=True) as collector:
            collector.read_only = True
            with pytest.raises(PlanningRefused) as declined:
                roll.advance(db, collector, root, due=day, **keys)
            assert declined.value.reason == "TESTUDO_EVIDENCE_CONFLICT"
            assert roll.read(db, **keys).tip.state == prior
            testudo_evidence.append(db, collector, root, day, receipt_sha256=sha256(raw).hexdigest())
        path.write_bytes(raw + b" ")
        with pytest.raises(ValueError):
            roll.advance(db, None, root, due=day, **keys)
        assert roll.read(db, **keys).tip.state == prior
    absent = tmp_path / "no-provider-files"
    with psycopg.connect(shadow, autocommit=True) as db:
        assert roll.advance(db, None, absent, due=day, **keys) == day
        assert roll.advance(db, None, absent, due=day, **keys) == day
        assert roll.read(db, **keys).tip.state == expected
        assert db.execute("SELECT count(*) FROM testudo_research.closes").fetchone() == (2,)
        assert not absent.exists()


def test_retrospective_approval_stays_bound_to_the_prior_book(start):
    _, _, expected, path, raw, *_ = start
    day = expected.signals.session
    obs = SimpleNamespace(receipt=SimpleNamespace(session=day, version="rc1-daily-recovered-1"),
                          receipt_sha256=sha256(raw).hexdigest(), predecessor="a"*64,
                          approval_sha256="b"*64, eligible={})
    for key, approval in (("a"*64, None), ("a"*64, "c"*64), ("c"*64, "b"*64)):
        saved = SimpleNamespace(tip=SimpleNamespace(key=key))
        with pytest.raises(PlanningRefused) as rejected:
            roll._selection(None, path.parents[1], saved, day, obs, approval)
        assert rejected.value.reason == "TESTUDO_OWNER_REVIEW_REQUIRED"
