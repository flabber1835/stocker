"""Detached replay uses original market observations and no account files."""

from contextlib import nullcontext
import copy
from dataclasses import replace
import gzip
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive_replay as archive
from stocker_batch import aegis_books, aegis_journal as log, aegis_max, testudo_evidence
from test_aegis_paper_source import _controller
import test_aegis_daily as sample
from test_aegis_cold_journal import case, launch, rebuild, stage


TOOLS = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))


@pytest.fixture
def shared(case, monkeypatch):
    stage(case)
    tip, _ = rebuild(case, sample.DAY)
    files = {"seed.json.gz": case.seed, "initial-actions.json": case.actions,
             "snapshot.zip": b"test snapshot", "identifiers.json": b"{}"}
    monkeypatch.setattr(archive.capture, "BOUNDARY",
                        {k: (None, log.digest(v)) for k, v in files.items()})
    return NS(source=case.root, files=files, tip=tip, expected=archive.proofs(case.root), db=case.db,
              observation=case.obs)


def _arguments(root, shared):
    log.write(root / "HOLD", b"OFFLINE RECOVERY ONLY\n")
    epoch = root / "epoch"
    epoch.mkdir(mode=0o700)
    for name, data in shared.files.items():
        log.write(epoch / name, data)
    return dict(root=root, store=root / "shared", epoch=epoch, market={}, due=sample.DAY,
                expected=shared.expected, lineage=shared.tip.lineage, binaries=TOOLS)


def test_proofs_bind_exposure_and_decoded_state(shared):
    result = shared.expected
    assert result["target"] == shared.tip.reading.target
    assert result["history"] == {str(sample.DAY): shared.tip.lineage}
    assert result["checkpoints"] == dict.fromkeys(("pending.gz", "latest.gz"),
                                                   log.digest(log.serialize(shared.tip.state)))
    assert result["app"] == archive.pins._APP and result["revision"] == archive.pins._REVISION
    path = shared.source / "latest.gz"
    data = log.read(path)
    path.write_bytes(data[:64] + gzip.compress(gzip.decompress(data[64:]), mtime=12345))
    assert log.read(path) != data and archive.proofs(shared.source) == result


def test_previous_checkpoint_uses_predecessor(shared):
    root = shared.source
    next_day = sample.CAL.next_session(sample.DAY).date()
    after = sample.CAL.next_session(next_day).date()
    entry = json.loads(log.read(root / "history" / f"{sample.DAY}.json"))
    entry["decision"].update(session=str(next_day), next_open=str(after))
    entry.update(previous=shared.tip.lineage, session=str(next_day), checkpoint=log.digest(b"second"))
    lineage = log.digest(log.encode(entry))
    log.write(root / "history" / f"{next_day}.json", log.encode(entry))
    log.write(root / "context" / f"{next_day}.json", b"market")
    status = root / "status.json"
    status.write_bytes(log.encode(dict(json.loads(log.read(status)), lineage=lineage, days=2,
                                       session=str(next_day), next_open=str(after))))
    previous = root / "previous.gz"
    log.write(previous, log.read(root / "latest.gz"))
    for name in ("pending.gz", "latest.gz"):
        (root / name).write_bytes(lineage.encode() + gzip.compress(b"second"))
    actual = archive.proofs(root)
    assert actual["checkpoints"]["previous.gz"] == shared.expected["checkpoints"]["latest.gz"]
    previous.write_bytes(log.read(root / "latest.gz"))
    with pytest.raises(ValueError):
        archive.proofs(root)


@pytest.mark.parametrize("fault", ["trading", "target", "private", "review", "context", "history", "identity",
                                   "pending.gz", "latest.gz", "prefix"])
def test_refuse_unverified_output(shared, fault):
    root = shared.source
    if fault == "trading":
        path = root / "status.json"
        path.write_bytes(log.encode(dict(json.loads(log.read(path)), trading_enabled=True)))
    elif fault == "target":
        path = root / "status.json"
        path.write_bytes(log.encode(dict(json.loads(log.read(path)), target=float(not shared.tip.reading.target))))
    elif fault == "private":
        log.write(root / "mandate.json", b"account")
    elif fault == "review":
        log.write(root / "reviews" / "private.json", b"approval")
    elif fault in ("history", "context"):
        path = root / fault / f"{sample.DAY}.json"
        path.write_bytes(log.read(path) + b" ")
    elif fault == "identity":
        path = root / "identity.json"
        path.write_bytes(log.encode(dict(json.loads(log.read(path)), app="0" * 64)))
    elif fault == "prefix":
        path = root / "latest.gz"
        path.write_bytes(b"0" * 64 + log.read(path)[64:])
    else:
        path = root / fault
        path.write_bytes(log.read(path)[:64] + gzip.compress(b"different checkpoint"))
    with pytest.raises(ValueError):
        archive.proofs(root)


def _mock_shadow(root, shared, monkeypatch):
    writer = NS(transaction=nullcontext, execute=lambda sql: NS(fetchone=lambda: (str(root / "data"),)))
    monkeypatch.setattr(archive.database, "_cluster", lambda *a: nullcontext((root, "owner")))
    monkeypatch.setattr(archive.database, "_connect",
                        lambda *a, readonly=True: nullcontext(shared.db if readonly else writer))
    monkeypatch.setattr(testudo_evidence, "initialize", lambda db: None)
    monkeypatch.setattr(archive.archive_days, "import_days",
                        lambda store, market, contexts, db, due: log.write(contexts / f"{due}.json", b"market"))


@pytest.mark.parametrize("fault", ["none", "lineage", "proof", "hold", "extra", "identifiers.json",
                                   "snapshot.zip", "initial-actions.json", "seed.json.gz"])
def test_independent_pins_and_hold(shared, tmp_path, monkeypatch, fault):
    root = tmp_path / "scratch"
    root.mkdir(mode=0o700)
    args = _arguments(root, shared)
    _mock_shadow(root, shared, monkeypatch)
    if fault == "none":
        actual = archive.replay(**args)
        assert actual.lineage == shared.tip.lineage
        assert log.serialize(actual.state) == log.serialize(shared.tip.state)
        return
    if fault == "lineage":
        args["lineage"] = "f" * 64
    elif fault == "proof":
        args["expected"]["history"][str(sample.DAY)] = "f" * 64
    elif fault == "hold":
        (root / "HOLD").write_bytes(b"")
    elif fault == "extra":
        log.write(args["epoch"] / "account.json", b"private")
    else:
        (args["epoch"] / fault).write_bytes(b"changed")
    with pytest.raises(ValueError):
        archive.replay(**args)
    assert (root / "replay").exists() == (fault in ("proof", "lineage"))


def test_disposable_shadow_read_only_replay(shared, monkeypatch):
    if not (TOOLS / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")

    def load(store, market, contexts, db, due):
        assert not db.read_only and not testudo_evidence.sessions(db)
        db.execute("INSERT INTO testudo_evidence.days VALUES (%s,%s,%s,%s)",
                   (due, sample.RECEIPT, sample.OBS, b"fixture"))
        log.write(contexts / f"{due}.json", b"market")

    def lookup(db, day):
        assert db.info.user == archive.database.READER and db.read_only
        assert db.execute("SELECT observation FROM testudo_evidence.days WHERE session=%s",
                          (day,)).fetchone() == (b"fixture",)
        return shared.observation

    monkeypatch.setattr(archive.archive_days, "import_days", load)
    monkeypatch.setattr(sample.daily.testudo_ingest, "sessions", testudo_evidence.sessions)
    monkeypatch.setattr(sample.daily.testudo_ingest, "lookup", lookup)
    with TemporaryDirectory() as temp:
        root = Path(temp)
        result = archive.replay(**_arguments(root, shared))
        assert result.reading == shared.tip.reading and not list(root.glob("pg-*"))
        assert log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n"


def test_month_end_rotation_and_newly_mature_helper(case, monkeypatch, tmp_path):
    """Replay through a voting change and a monthly launch using synthetic sessions."""
    cold, calendar = archive.cold, sample.CAL
    seed = log.unpack(case.seed)
    start = aegis_max.START
    newer = calendar.session_offset(start, -58).date()

    def checked(_):
        controller, reading = _controller()
        controller.helpers = (*controller.helpers, aegis_max.Helper(newer, prior=59))
        return controller, replace(reading, voters=60)

    first = checked(None)[0].helpers[0].start
    seed["books"][str(newer)] = seed["books"][aegis_books.MAIN]
    seed = gzip.compress(log.serialize(seed))
    anchor = log.digest(log.encode([log.VERSION, cold.daily.aegis_max.FROZEN, log.digest(seed),
                                    log.digest(case.actions)]))
    monkeypatch.setattr(cold.pins, "_ANCHOR", anchor)
    monkeypatch.setattr(cold.daily.aegis_max, "checked", checked)
    monkeypatch.setattr(archive.capture, "BOUNDARY", {"seed.json.gz": (None, log.digest(seed)),
                                                     "initial-actions.json": (None, log.digest(case.actions))})
    sessions = [x.date() for x in calendar.sessions_in_range(start, calendar.session_offset(start, 17))][1:]
    observations = {}
    for day in sessions:
        obs = copy.deepcopy(case.obs)
        obs.receipt.session = obs.catalog.session = day
        obs.receipt_sha256 = log.digest(f"receipt-{day}".encode())
        obs.digest = log.digest(f"obs-{day}".encode())
        obs.prices.sessions = (day,)
        for equity in obs.prices.equities.values():
            equity.bars[0].session = day
        obs.actions = sample.actions(day)
        observations[day] = obs
        case.control.receipts[day] = obs.receipt_sha256
        log.write(case.contexts / f"{day}.json", str(day).encode())

    def decode(payload, day, record):
        assert payload == str(day).encode() and observations[day] is record
        i = sessions.index(day)
        ctx = sample.market.Observation(session=day, prior_spy_close=100. + i, prior_bil_close=90.,
                                        spy_close=101. + i, spy_cash=0., bil_open=90., bil_close=90.,
                                        bil_cash=0., bil_ratio=1.)
        return ctx, {calendar.session_offset(day, -n).date(): 410 for n in (2, 128)}

    def execute(query):
        if query == "SHOW transaction_read_only":
            return NS(fetchone=lambda: ("on",))
        assert query == "SELECT session, digest FROM testudo_evidence.days"
        return [(d, record.digest) for d, record in observations.items()]

    monkeypatch.setattr(cold.daily.aegis_context, "decode", decode)
    monkeypatch.setattr(cold.daily.testudo_ingest, "lookup", lambda db, d: observations[d])
    case.db.execute = execute
    proofs = []
    for idx in range(2):
        target = tmp_path / f"journal-{idx}"
        tip, _ = cold.build(target, case.db, case.snapshot, seed, case.actions, case.contexts, sessions[-1])
        assert tip.reading.voters == 60
        assert str(first) not in tip.state["books"] and str(newer) in tip.state["books"]
        assert "2016-08-01" in tip.state["books"]
        proofs.append(archive.proofs(target))
    assert proofs[0] == proofs[1] and len(proofs[0]["history"]) == 17
