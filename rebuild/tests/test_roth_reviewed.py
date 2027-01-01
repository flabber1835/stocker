"""Exact release records on both initial construction and restart. Synthetic data only."""

from copy import deepcopy
from dataclasses import replace
import sys

import pytest

from stocker_batch import aegis_journal as log, aegis_reviewed as reviewed
import test_roth_rate_rollover as sample


DAY = sample.DEC
BODY = str(DAY).encode()
FIELDS = ("previous", "receipt", "observation", "supplement", "reviews", "lineage")


@pytest.fixture(scope="module")
def approved():
    assert reviewed.CLOSES == ()
    tip, controller = sample._seed()
    obs = sample._obs(DAY)
    with sample.replay._paired() as witnessed:
        _, entry, _ = log.transition(tip, controller, obs, sample._terms(sample.PRIOR, "1"),
                                     BODY, sample._decode, unheld=sample._absence)
    return reviewed.Close(DAY, tip.lineage, obs.receipt_sha256, obs.digest, log.digest(BODY),
                          log.digest(log.encode(witnessed)), log.digest(entry))


def _append(root, controller, tip, proof=sample._absence):
    for name in ("history", "context"):
        (root / name).mkdir(mode=0o700)
    return log.append(root, tip, controller, sample._obs(DAY), sample._terms(sample.PRIOR, "1"),
                      BODY, sample._decode, unheld=proof)


def _restart(root, controller):
    obs = sample._obs(DAY)
    return log.restore(root, b"", sample.ANCHOR, controller, None,
                       {DAY: obs.receipt_sha256}, {DAY: obs.digest}, repair=False)


@pytest.fixture
def journal(approved, monkeypatch, tmp_path):
    monkeypatch.setattr(reviewed, "CLOSES", (approved,))
    tip, controller = sample._seed()
    updated = _append(tmp_path, deepcopy(controller), tip)
    assert updated.lineage == approved.lineage
    assert _restart(tmp_path, deepcopy(controller)).lineage == approved.lineage
    return tmp_path, controller


def _mutate(monkeypatch, pin, change):
    if change == "missing":
        replacement = ()
    elif change == "duplicate":
        replacement = (pin, pin)
    elif change == "moved":
        replacement = (replace(pin, day=sample.MON),)
    elif change == "runtime":
        monkeypatch.setitem(sys.modules, "aegis_capture.rate_rule", None)
        replacement = (pin,)
    else:
        assert change in FIELDS and getattr(pin, change) != "f" * 64
        replacement = (replace(pin, **{change: "f" * 64}),)
    monkeypatch.setattr(reviewed, "CLOSES", replacement)


@pytest.mark.parametrize("change", (*FIELDS, "missing", "duplicate", "moved", "runtime"))
def test_release_mismatch_blocks_cached_restart(journal, approved, monkeypatch, change):
    root, controller = journal
    _mutate(monkeypatch, approved, change)
    with pytest.raises(ImportError if change == "runtime" else ValueError):
        _restart(root, controller)
    assert controller.native.session == sample.PRIOR


@pytest.mark.parametrize("change", (*FIELDS, "duplicate", "runtime", "alias", "owned", "unknown"))
def test_refusal_precedes_controller_and_writes(tmp_path, monkeypatch, approved, change):
    tip, controller = sample._seed()
    proof = sample._absence
    monkeypatch.setattr(reviewed, "CLOSES", (approved,))
    if change == "alias":
        original = sample.rate_rule.rate_screen

        def alias(*args, **kwargs):
            panel, _, audit = original(*args, **kwargs)
            return panel, panel, audit

        monkeypatch.setattr(sample.rate_rule, "rate_screen", alias)
    elif change == "owned":
        proof = lambda *_: False
    elif change == "unknown":
        proof = None
    else:
        _mutate(monkeypatch, approved, change)
    with pytest.raises(ImportError if change == "runtime" else ValueError):
        _append(tmp_path, controller, tip, proof)
    assert controller.native.session == sample.PRIOR
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize("bad", ["", "0" * 64, "B" * 64, "f" * 63, "x" * 64, None])
def test_no_incomplete_close(approved, bad):
    for name in FIELDS:
        with pytest.raises(ValueError):
            replace(approved, **{name: bad})


def test_witness_is_private_even_on_failure(approved):
    assert reviewed.lookup(DAY) is None
    check = log._ordinary_audit
    with pytest.raises(ValueError):
        with sample.replay._paired() as audit:
            with pytest.raises(ValueError):
                log._ordinary_audit(DAY, [])
            tip, controller = sample._seed()
            log.transition(tip, controller, sample._obs(DAY), sample._terms(sample.PRIOR, "1"),
                           BODY, sample._decode, unheld=sample._absence)
            log._ordinary_audit(DAY, audit)
            with pytest.raises(ValueError):
                log._ordinary_audit(sample.MON, audit)
            log._ordinary_audit(DAY, [dict(audit[0], symbol="OTHER")])
    assert log._ordinary_audit is check
    with pytest.raises(ValueError):
        check(DAY, audit)


def test_even_matching_digests_cannot_admit_unrelated_edits(approved):
    rate = dict(rule="unowned-rate", symbol="ABC")
    other = dict(rule="unowned-window", symbol="XYZ")
    for audit in (None, [], [other], [rate, rate], [other, rate], [rate, other, other],
                  [rate, dict(other, symbol="ABC")], [rate, dict(other, rule="rename-warmup")]):
        pin = replace(approved, reviews=log.digest(log.encode(audit)))
        with pytest.raises(ValueError):
            pin.outcome(audit, pin.reviews, pin.lineage)
