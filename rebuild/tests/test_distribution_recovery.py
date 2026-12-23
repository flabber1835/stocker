"""The supervised repair must not run in the automatic path or modify an unprepared opening."""

from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import recovery
from stocker_batch import rc1_collect, rc1_late_distribution as late, rc1_qualify
from stocker_batch.planning import PlanningRefused
from test_rc1_restart import counts, interrupt_publication, recover, sealed


def test_scheduled_replay_cannot_request_a_review(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "command", Mock(side_effect=AssertionError("should never execute")))
    with pytest.raises(SystemExit) as exc:
        recovery.main(["replay", "x", str(tmp_path), "pin", "--scheduled", "--review-distribution",
                       str(tmp_path), "proof", "digest"])
    assert exc.value.code == 2


def test_must_resume_one_existing_prepared_session(sealed, monkeypatch):
    r = sealed
    source = (r.root, b"untrusted", "0" * 64)
    first = r.days[0]
    before = rc1_collect.latest(r.db)
    assert recover(r, True, through=first, distribution=source)["status"] == "blocked"
    assert counts(r) == (1, 0, 0)
    interrupt_publication(r, monkeypatch)
    prove = Mock(side_effect=PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Refused"))
    monkeypatch.setattr(late, "reviewed_proof", prove)
    assert recover(r, True, distribution=source)["status"] == "blocked"
    assert recover(r, False, through=first, distribution=source)["status"] == "blocked"
    prove.assert_not_called()
    assert recover(r, True, through=first, distribution=source)["reason"] == "RC1_PRIOR_ACTION_CONFLICT"
    prove.assert_called_once()
    assert counts(r) == (1, 1, 20) and rc1_collect.latest(r.db) == before
    assert recover(r, True, through=first)["replayed"] == 1
    assert recover(r, True, through=first, distribution=source)["status"] == "blocked"
    prove.assert_called_once()


def test_review_rolls_back_then_survives_ordinary_successor(sealed, monkeypatch):
    r = sealed
    first = r.days[0]
    before = rc1_collect.latest(r.db)
    interrupt_publication(r, monkeypatch)
    evidence = b'{"witness":"sealed"}'
    digest = sha256(evidence).hexdigest()
    party = SimpleNamespace(asset=next(iter(rc1_collect.restore(r.db, before)[1].series)))
    review = SimpleNamespace(evidence=digest, parent=party, distributed=party)
    proof = late.Proof(review, before[3], bytes(32), evidence)
    monkeypatch.setattr(late, "reviewed_proof", Mock(return_value=proof))
    correct = Mock(side_effect=lambda db, root, day, bound, row, prior, *args: prior)
    monkeypatch.setattr(late, "correct", correct)
    source = (r.root, evidence, digest)
    with monkeypatch.context() as mp:
        mp.setattr(rc1_qualify.Observation, "project", Mock(side_effect=InterruptedError()))
        assert recover(r, True, through=first, distribution=source)["status"] == "blocked"
    assert rc1_collect.latest(r.db) == before and counts(r) == (1, 1, 20)
    correct.assert_called_once()
    assert recover(r, True, through=first, distribution=source)["replayed"] == 1
    assert recover(r, True, through=r.days[1])["replayed"] == 1
    assert correct.call_count == 2 and correct.call_args.args[3] is proof
    _, saved = rc1_collect.restore(r.db, rc1_collect.latest(r.db))
    assert saved.distribution == (digest, evidence.decode())
