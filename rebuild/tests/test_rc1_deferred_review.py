"""Delay a simulated decision without moving the market observation date."""

from datetime import timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, rc1_daily, rc1_rehearsal, rc1_review_evidence as evidence
from stocker_batch.planning import PlanningRefused
from test_rc1_auto_review import review_source
from test_rc1_restart import counts, recover, sealed as sealed


@pytest.fixture
def behind(sealed):
    return review_source(sealed, through=sealed.days[-3])


def retain(r):
    before = counts(r)
    with pytest.raises(PlanningRefused) as error:
        r.publish()
    assert error.value.reason == "RC1_REVIEW_EVIDENCE_SAVED"
    assert counts(r) == before and not r.path.exists()
    return evidence.path(r.root, r.day)


@pytest.mark.parametrize("extra", [0, 125])
def test_collect_while_behind_then_replay_only_with_the_matching_predecessor(behind, extra):
    r = behind
    original = rc1_daily.receipt_path(r.root, r.day).read_bytes()
    bars = r.source.historical_rows.side_effect

    def later(*args):
        data = bars(*args)
        for series in data.values():
            for bar in series.values():
                bar["v"] += extra
        return data

    r.source.historical_rows.side_effect = later
    path = retain(r)
    observed, digest = evidence.read(r.root, r.day)
    assert observed.observed == r.now() and observed.account == r.account
    assert r.source.historical_rows.call_count == 2
    r.source._get_json.side_effect = r.source.historical_rows.side_effect = AssertionError("no provider")
    assert retain(r) == path
    assert recover(r)["reason"] == "RC1_DISTRIBUTION_REVIEW_REQUIRED"
    assert not r.path.exists()
    later = r.now() + timedelta(days=2)
    decision_time = later + timedelta(minutes=1)
    result = recover(r, True, now=later, decision_clock=lambda: decision_time)
    assert result["status"] == "ready" and result["replayed"] == 2
    review, _ = rc1_rehearsal.read_review(r.path)
    assert review.deferred.decided_at == decision_time and review.deferred.evidence_sha256 == digest
    assert int(review.reference.split(":")[1]) == int(r.now().timestamp())
    assert recover(r, True, now=later)["replayed"] == 0
    assert rc1_daily.receipt_path(r.root, r.day).read_bytes() == original
    path.unlink()
    assert recover(r, True, now=later)["status"] == "blocked"


@pytest.mark.parametrize("fault", ["account", "scope", "prior", "market", "time", "prices", "approval"])
def test_reject_resealed_wrong_evidence_preserving_the_verified_prefix(behind, fault):
    r = behind
    path = retain(r)
    saved, _ = evidence.read(r.root, r.day)
    if fault == "account":
        saved = saved.model_copy(update=dict(account=UUID(int=888)))
    elif fault == "scope":
        sid = next(iter(saved.listings))
        saved.listings[sid] = saved.listings[sid].model_copy(update=dict(issuer_id="different"))
    elif fault in ("prior", "market"):
        field = "previous_receipt" if fault == "prior" else "receipt"
        saved = saved.model_copy(update={field: "0" * 64})
    elif fault == "time":
        saved = saved.model_copy(update=dict(observed=saved.observed + timedelta(minutes=1)))
    elif fault == "prices":
        ticker = next(iter(saved.prices))
        a, b = saved.prices[ticker]
        saved.prices[ticker] = a, b.model_copy(update=dict(adjusted=b.adjusted.model_copy(update={"c": b.adjusted.c + 1})))
    else:
        extra = r.root / "dividend-evidence"
        extra.mkdir(mode=0o700)
        (extra / r.path.name).write_text("{}")
    path.write_bytes(saved.encode())
    result = recover(r, True, decision_clock=r.now)
    assert result["status"] == "blocked" and result["last_verified"] == str(r.days[-2])
    assert result["replayed"] == 1 and not r.path.exists() and path.exists()


def test_replay_never_recreates_a_prepared_review(behind, monkeypatch):
    r = behind
    retain(r)
    assert recover(r, True, through=r.days[-2])["status"] == "ready"
    monkeypatch.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
    assert recover(r, True, decision_clock=r.now)["reason"] == "RC1_OPENING_UNRESOLVED"
    r.path.unlink()
    assert recover(r, True)["status"] == "blocked" and not r.path.exists()
    execution.run_simulated_open.assert_called_once()


def test_previous_manual_receipt_must_match_after_review_before_preparation(behind, monkeypatch):
    r = behind
    retain(r)
    assert recover(r, True, through=r.days[-2])["status"] == "ready"
    before = counts(r)
    with monkeypatch.context() as stopped:
        stopped.setattr(rc1_rehearsal, "rehearse_locked", Mock(side_effect=RuntimeError("interrupted")))
        assert recover(r, True, decision_clock=r.now)["status"] == "blocked"
    assert r.path.exists() and counts(r) == before
    path = rc1_daily.receipt_path(r.root, r.days[-2])
    original = path.read_bytes()
    receipt = rc1_daily.Receipt.model_validate_json(original)
    path.write_bytes(receipt.model_copy(update={"captured_at": receipt.captured_at - timedelta(seconds=1)}).encode())
    assert recover(r, True)["reason"] == "RC1_DAILY_INVALID"
    assert counts(r) == before
    path.write_bytes(original)
    assert recover(r, True)["replayed"] == 1


def test_incomplete_provider_observation_never_invalidates_market_collection(behind):
    r = behind
    receipt = rc1_daily.receipt_path(r.root, r.day)
    original = receipt.read_bytes()
    r.source.historical_rows.side_effect = lambda *args: {}
    with pytest.raises(PlanningRefused):
        r.publish()
    assert not r.path.exists() and not evidence.path(r.root, r.day).exists()
    assert receipt.read_bytes() == original
    rc1_daily.verify_day(r.db, r.root, r.day)
