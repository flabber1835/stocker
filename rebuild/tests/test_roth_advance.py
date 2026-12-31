"""One native session, detached replay and receipt-last publication for Roth."""

from copy import deepcopy
from datetime import date, datetime, timezone
import gzip
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store
from aegis_backup import capture, database, envelope
from aegis_roth import advance as worker
from stocker_batch import aegis_journal as log, testudo_evidence
from stocker_batch.postgres import canonical_json
from test_aegis_archive_replay import TOOLS
from test_aegis_cold_journal import case, launch
import test_aegis_daily as sample
from test_aegis_roth_guest import guest_home


CONTEXT = b'{"schema":"aegis-context/5"}'
PACKED = gzip.compress(b"synthetic", mtime=0)


def _frame(path, due, payload=CONTEXT):
    path.mkdir(mode=0o700)
    row = dict(session=str(due), receipt_sha256=sample.RECEIPT, digest=sample.OBS)
    log.write(path / "day.json", canonical_json(row))
    log.write(path / "observation.gz", PACKED)
    log.write(path / "context.json", payload)
    return path


@pytest.mark.parametrize("fault", ["revision", "gap", "future", "pin", "extra", "unselected", "old-context",
                                    "duplicate", "recovered", "wrong-date", "private", "prior-close"])
def test_bad_inputs_stop_before_new_replay(guest_home, tmp_path, monkeypatch, fault):
    g = guest_home
    due = date(2026, 12, 31)
    now = datetime(2026, 12, 31, 22, tzinfo=timezone.utc)
    if fault == "revision":
        due = date(2026, 12, 30)
    if fault == "gap":
        due = date(2027, 1, 4)
        now = datetime(2027, 1, 4, 22, tzinfo=timezone.utc)
    if fault == "future":
        now = now.replace(hour=21, minute=44)
    monkeypatch.setattr(worker.aegis_context, "_clock", lambda: now)
    if fault == "pin":
        g.pins["lineage"] = "0" * 64
    if fault == "extra":
        g.pins["source_sha256"] = "1" * 64
    if fault == "unselected":
        log.write(g.shared / "full.aegis", b"unrelated")
    payload = {"old-context": b'{"schema":"aegis-context/4"}',
               "duplicate": b'{"schema":"other","schema":"aegis-context/5"}'}.get(fault, CONTEXT)
    frame = _frame(tmp_path / "frame", date(2026, 12, 30) if fault == "wrong-date" else due, payload)
    if fault == "private":
        log.write(frame / "mandate.json", b"private")
    if fault == "recovered":
        record = NS(receipt=NS(version="rc1-daily-recovered-1"), predecessor="a" * 64, approval_sha256="b" * 64)
        monkeypatch.setattr(testudo_evidence, "_decode", lambda *a: record)
    else:
        monkeypatch.setattr(archive_days, "_check", lambda *args: None)
    monkeypatch.setattr(archive, "_reserve", lambda *a: None)
    monkeypatch.setattr(capture, "BIN", tmp_path)
    monkeypatch.setattr(worker, "_candidate", lambda *a: pytest.fail("unchecked input reached a new replay"))

    def restore(*args):
        assert fault == "prior-close"
        return dict(close="2026-12-29")

    monkeypatch.setattr(archive, "restore", restore)
    before = {p.name: p.read_bytes() for p in g.shared.iterdir()}
    with pytest.raises(ValueError):
        worker.advance(g.shared, g.pins, frame, due)
    assert before == {p.name: p.read_bytes() for p in g.shared.iterdir()}


def test_prior_history_epoch_and_each_native_pin_must_survive():
    due = date(2026, 12, 31)
    old = dict(epoch="epoch", market=dict(days=[dict(session="2026-12-30", sha256="day")]),
               strategy=dict(history={"2026-12-30": "prior"}))
    new = dict(deepcopy(old), lineage="next", close=str(due))
    new["market"]["days"].append(dict(session=str(due), sha256="added"))
    new["strategy"]["history"][str(due)] = "next"
    worker._continuity(old, new, due, "added")
    for path in [("epoch",), ("close",), ("market", "days", 0, "sha256"), ("market", "days", 1, "sha256"),
                 ("strategy", "history", "2026-12-30"), ("strategy", "history", str(due))]:
        bad = deepcopy(new)
        target = bad
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = "changed"
        with pytest.raises(ValueError):
            worker._continuity(old, bad, due, "added")


@pytest.mark.parametrize("disagree", [False, True])
def test_from_epoch_through_independent_pg16_restore(case, tmp_path, monkeypatch, disagree):
    """Use synthetic market values with real PG16, cold books, frame and receipt handling."""
    if not (TOOLS / "initdb").exists():
        pytest.skip("PostgreSQL 16 tools unavailable")
    shared, inputs = tmp_path / "shared", tmp_path / "inputs"
    for path in (shared, inputs, inputs / "context"):
        path.mkdir(mode=0o700)
    store.role(shared, "shared", initialize=True)
    files = {"seed.json.gz": case.seed, "initial-actions.json": case.actions,
             "snapshot.zip": b"test snapshot", "identifiers.json": b"{}"}
    for name, data in files.items():
        log.write(inputs / name, data)
    monkeypatch.setattr(capture, "BOUNDARY", {k: (None, log.digest(v)) for k, v in files.items()})
    monkeypatch.setattr(capture, "BIN", TOOLS)
    monkeypatch.setattr(archive, "_reserve", lambda *a: None)
    monkeypatch.setattr(worker.aegis_context, "decode", lambda b, d, obs: sample.decode(b"market", d, obs))

    def check(*args):
        assert args == (sample.DAY, sample.RECEIPT, sample.OBS, PACKED, CONTEXT)

    def lookup(db, day):
        assert db.info.user == database.READER and db.read_only
        assert db.execute("SELECT observation FROM testudo_evidence.days WHERE session=%s",
                          (day,)).fetchone() == (PACKED,)
        return case.obs

    monkeypatch.setattr(archive_days, "_check", check)
    monkeypatch.setattr(sample.daily.testudo_ingest, "lookup", lookup)
    start = sample.am.START
    with archive.recovery._scratch() as root:
        tip, _ = worker.cold.build(root / "replay", case.db, case.snapshot, case.seed,
                                   case.actions, case.contexts, start)
        with database._cluster(root, TOOLS) as (socket, owner):
            with database._connect(socket, database.DATABASES["shadow"], owner, readonly=False) as db:
                testudo_evidence.initialize(db)
                meta = dict(close=str(start), lineage=tip.lineage)
                key = archive._publish(root, inputs, shared, meta, db)
        receipt = archive._market_result(root, tip, key)
        store._record(commit.path(shared, key), canonical_json(receipt))
    monkeypatch.setattr(sample.daily.testudo_ingest, "sessions", testudo_evidence.sessions)
    pins = dict(meta, shared_sha256=key)
    frame = _frame(tmp_path / "new", sample.DAY)
    before = {p: p.read_bytes() for p in shared.iterdir()}
    rebuild = archive._rebuild
    calls = []

    def detached(root, selected, digest, *args):
        calls.append(digest)
        if digest != key:
            assert not commit.path(shared, digest).exists()
        result = rebuild(root, selected, digest, *args)
        if digest != key and disagree:
            return NS(reading=result.reading, state=result.state, lineage="0" * 64)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(archive, "_rebuild", detached)
        if disagree:
            with pytest.raises(ValueError):
                worker.advance(shared, pins, frame, sample.DAY)
            assert list(shared.glob("*.verified.json")) == [commit.path(shared, key)]
        else:
            accepted = worker.advance(shared, pins, frame, sample.DAY)
    assert len(calls) == 2 and calls[0] == key != calls[1]
    assert all(p.read_bytes() == data for p, data in before.items())
    if not disagree:
        assert accepted == archive.restore(shared, accepted["shared_sha256"], accepted["lineage"])
        assert accepted["close"] == str(sample.DAY) and accepted["status"] == "verified"
        assert accepted["recovery_hold"] and not accepted["trading_enabled"]
        store.check_day(shared, sample.DAY, envelope.frame_digest(frame))
