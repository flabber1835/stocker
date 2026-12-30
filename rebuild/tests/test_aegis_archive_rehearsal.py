"""Service-owned detached recovery compares exact evidence, never counts alone."""

from contextlib import nullcontext
import json
from pathlib import Path
import shutil
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive_rehearsal as worker
from stocker_batch import aegis_journal as log
from stocker_batch.postgres import canonical_json
from test_aegis_archive_replay import case, launch, shared


@pytest.fixture
def trial(tmp_path, shared, monkeypatch):
    """Two independent copies of a real cold journal with synthetic account evidence."""
    home = tmp_path / "home"
    inputs = home / "inputs"
    for folder in (home, inputs, inputs / "shared", inputs / "private"):
        folder.mkdir(mode=0o700)
    log.write(inputs / "full.aegis", b"full")
    day = str(shared.tip.reading.session)
    pins = dict(source_sha256=log.digest(b"full"), shared_sha256="b" * 64, account_sha256="c" * 64,
                close=day, opening=day, lineage=shared.tip.lineage)
    log.write(inputs / "pins.json", canonical_json(pins))
    full = home / ("recovered-max-" + pins["source_sha256"])
    split = home / ("recovered-split-" + pins["source_sha256"])
    common = dict(status="retained", close=day, opening=day, lineage=pins["lineage"], shadow=day,
                  observed=day + "T21:00:00+00:00", approvals=1, positions=1, orders=3,
                  trading_enabled=False, newer_evidence=False, comparison="offline")
    proof = dict(sha256=log.digest(b"paper"), sequence=dict(last_value=2), tables={"plans": "original"})
    meta = dict(close=day, lineage=pins["lineage"], mandate=log.digest(b"mandate"))

    def held(root):
        root.mkdir(mode=0o700)
        log.write(root / "HOLD", worker.archive.HOLD)

    def account_files(folder):
        for path in (folder, folder / "reviews", folder / "records"):
            path.mkdir(mode=0o700)
        log.write(folder / "mandate.json", b"mandate")
        log.write(folder / "reviews" / f"{day}.json", b"review")

    def extract(source, digest, lineage):
        assert (source, digest, lineage) == (inputs / "full.aegis", pins["source_sha256"], pins["lineage"])
        held(full)
        payload = full / "payload"
        held(payload)
        shutil.copytree(shared.source, payload / "replay")
        evidence = payload / "evidence"
        account_files(evidence)
        log.write(evidence / "backup.json", canonical_json(meta))
        db = evidence / "database"
        db.mkdir(mode=0o700)
        log.write(db / "database.json", canonical_json(dict(paper=proof)))
        log.write(db / "paper.dump", b"paper")
        result = dict(common, held=False, stale=False)
        log.write(full / "verified.json", log.encode(dict(result, status="verified", sha256=digest)))
        return result

    def restore(store, digest, lineage, *, private, account, source, retain):
        assert (store, private, retain) == (inputs / "shared", inputs / "private", split)
        keys = ("shared_sha256", "lineage", "account_sha256", "source_sha256")
        assert (digest, lineage, account, source) == tuple(pins[k] for k in keys)
        held(split)
        shutil.copytree(shared.source, split / "replay")
        folder = split / "account"
        account_files(folder)
        log.write(folder / "paper.dump", b"paper")
        manifest = dict(source_sha256=source, shared_sha256=digest, backup=meta, paper=proof,
                        evidence=worker.archive_account._evidence(folder))
        log.write(folder / "account.json", canonical_json(manifest))
        (split / "manifest").mkdir(mode=0o700)
        market = dict(close=day, lineage=lineage, strategy=shared.expected)
        log.write(split / "manifest/shared.json", canonical_json(market))
        result = dict(common | pins, recovery_hold=True, attention=False, stale_at_capture=False,
                      held_at_capture=False, voters=shared.tip.reading.voters,
                      books=len(shared.tip.state["books"]), target=shared.tip.reading.target)
        log.write(split / "verified.json", canonical_json(result))
        return result

    monkeypatch.setattr(worker.daily, "BASE", home / "testudo")
    monkeypatch.setattr(worker.archive, "_reserve", lambda *args: None)
    monkeypatch.setattr(worker.recovery, "extract", extract)
    monkeypatch.setattr(worker.archive, "restore", restore)
    result = worker.rehearse(home, {})
    return NS(home=home, full=full, split=split, pins=pins, result=result, target=shared.tip.reading.target)


def test_retains_both_without_disclosing_private_evidence_or_reusing_a_destination(trial):
    t = trial
    assert t.result == dict(status="verified", trading_enabled=False, recovery_hold=True, books=61, voters=60,
                            positions=1, target=t.target, close=t.pins["close"], opening=t.pins["opening"])
    with pytest.raises(ValueError):
        worker.rehearse(t.home, {})
    assert worker.compare(t.full, t.split, t.pins) == t.result
    for key in t.pins:
        with pytest.raises(ValueError):
            worker.compare(t.full, t.split, dict(t.pins, **{key: "changed"}))


def test_equal_counts_are_insufficient(trial):
    t = trial
    payload = t.full / "payload"
    account = t.split / "account"
    for path in (t.full / "HOLD", payload / "HOLD", t.split / "HOLD", account / "mandate.json",
                 account / "paper.dump", payload / "evidence/database/paper.dump",
                 account / "reviews" / (t.pins["close"] + ".json"), t.split / "replay/latest.gz"):
        before = path.read_bytes()
        path.write_bytes(b"changed")
        with pytest.raises(ValueError):
            worker.compare(t.full, t.split, t.pins)
        path.write_bytes(before)
    for path, field, replacement in (
        (t.full / "verified.json", "held", True), (t.full / "verified.json", "stale", True),
        (t.split / "verified.json", "attention", True), (t.split / "verified.json", "target", 0.42),
        (t.split / "verified.json", "trading_enabled", True), (t.split / "verified.json", "newer_evidence", True),
        (t.split / "verified.json", "comparison", "matched"), (account / "account.json", "paper", {"sequence": 3}),
        (t.split / "manifest/shared.json", "strategy", {"history": {}}),
    ):
        before = path.read_bytes()
        path.write_bytes(canonical_json(dict(json.loads(before), **{field: replacement})))
        with pytest.raises(ValueError):
            worker.compare(t.full, t.split, t.pins)
        path.write_bytes(before)
    (payload / "pg-unclosed").mkdir()
    with pytest.raises(ValueError):
        worker.compare(t.full, t.split, t.pins)


def test_reject_ambiguous_or_unsafe_inputs(trial):
    inputs = trial.home / "inputs"
    pins = inputs / "pins.json"
    for raw in (canonical_json(dict(trial.pins, unused="field")), canonical_json(dict(trial.pins, close="20261229")),
                canonical_json(dict(trial.pins, account_sha256="A" * 64)), b'{"close":"x","close":"y"}'):
        pins.write_bytes(raw)
        with pytest.raises(ValueError):
            worker._inputs(inputs)
    pins.write_bytes(canonical_json(trial.pins))
    pins.chmod(0o644)
    with pytest.raises(ValueError):
        worker._inputs(inputs)


def test_kit_isolation(tmp_path, monkeypatch):
    kit = tmp_path / "testudo/release-0a1c5525d"
    script = kit / "rebuild/aegis_backup/archive_rehearsal.py"
    script.parent.mkdir(parents=True)
    script.touch()
    monkeypatch.setattr(worker, "__file__", str(script))
    monkeypatch.setattr(worker.daily, "BASE", kit.parent)
    env = dict(HOME=str(tmp_path), PATH="/usr/bin:/bin", LANG="C.UTF-8")
    monkeypatch.setattr(worker.os, "environ", env)
    monkeypatch.setattr(worker.os, "getuid", lambda: 1002)
    monkeypatch.setattr(worker.os, "geteuid", lambda: 1002)
    monkeypatch.setattr(worker.pwd, "getpwuid", lambda _: NS(pw_name="stocker-testudo"))
    flags = NS(isolated=True, dont_write_bytecode=True)
    monkeypatch.setattr(worker, "sys", NS(argv=[str(script)], flags=flags, executable=str(worker.daily.RUNTIME)))
    links = ["header", "header", "lo: ..."]
    monkeypatch.setattr(Path, "read_text", lambda _: "\n".join(links))
    assert worker._environment() == tmp_path
    links.append("eth0: ...")
    with pytest.raises(ValueError):
        worker._environment()
    links.pop()
    env["PGHOST"] = "unexpected"
    with pytest.raises(ValueError):
        worker._environment()
    del env["PGHOST"]
    (kit.parent / "state").mkdir()
    with pytest.raises(ValueError):
        worker._environment()


def test_failures_are_redacted(tmp_path, monkeypatch, capsys):
    def fail(home, progress):
        progress.update(phase="split")
        raise ValueError("private records")

    monkeypatch.setattr(worker.os, "umask", lambda *_: None)
    monkeypatch.setattr(worker.resource, "setrlimit", lambda *_: None)
    monkeypatch.setattr(worker, "_environment", lambda: tmp_path)
    monkeypatch.setattr(worker.archive_lock, "exclusive", nullcontext)
    hooks = []
    monkeypatch.setattr(worker.sys, "addaudithook", hooks.append)
    monkeypatch.setattr(worker, "rehearse", fail)
    assert worker.main() == 1
    assert hooks == [worker.portable._offline]
    assert json.loads(capsys.readouterr().out) == dict(status="failed", trading_enabled=False, phase="split")
