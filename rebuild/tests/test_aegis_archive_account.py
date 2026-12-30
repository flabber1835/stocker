"""Account archives are bound to one verified replay and remain under HOLD."""

from contextlib import nullcontext
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import UUID

import pytest

from aegis_backup import archive_account as account, archive_store as store, capture, database, journal
from deploy import aegis_incident as incident
from stocker_batch import aegis_journal as log
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_backup_database import ACCOUNT, TOOLS, _sample


SOURCE, SHARED = "a" * 64, "b" * 64
DAY = "2025-12-29"
RELEASE = "max-incident-evidence-" + "1" * 12
GRANT = "max-consumed-" + "2" * 64 + ".json"


@pytest.fixture
def evidence(tmp_path):
    source, private, root = (tmp_path / name for name in ("backup", "private", "restore"))
    for path in (source, private, root, source / "reviews", source / "records", source / "records" / RELEASE,
                 source / "database", root / "replay", root / "replay/history"):
        path.mkdir(mode=0o700)
    store.role(private, "private", initialize=True)
    log.write(root / "HOLD", b"OFFLINE RECOVERY ONLY\n")
    log.write(root / "replay/history" / f"{DAY}.json", b"regenerated")
    log.write(source / "records" / GRANT, b"grant")
    log.write(source / "records" / RELEASE / "released-review.json", b"release")
    log.write(source / "reviews" / f"capture-{DAY}.json", b"review")
    log.write(source / "records/max-incident.json", b"incident")
    log.write(source / "seed.json.gz", b"shared material")
    log.write(source / "database/shadow.dump", b"market data")
    log.write(source / "database/paper.dump", b"private data")
    proof = dict(sha256=log.digest(b"private data"), sequence=dict(last_value=3, is_called=True), tables={})
    log.write(source / "database/database.json", log.encode(dict(version=1, paper=proof, shadow={"other": 1})))
    mandate = dict(mode=journal.host.RECURRING, revision=journal.switch.PAPER, app=journal.switch.PAPER_APP,
                   collector="f" * 64, paper=str(ACCOUNT), bill=str(UUID(int=2)),
                   first=str(journal.host.DAY), last=None, cash="124999.68")
    log.write(source / "mandate.json", log.encode(mandate))
    market = dict(identity="a" * 64, due=DAY, close="2025-12-26", captured=True, pin="c" * 64, inputs="d" * 64)
    tip = NS(reading=NS(session=date.fromisoformat(DAY)), lineage=log.digest(b"regenerated"))
    backup = dict(format=capture.FORMAT, observed="2025-12-30T16:20:00+00:00", close=DAY, lineage=tip.lineage,
                  market=market, stops=dict(incident=True, manual=False, attention=False),
                  mandate=log.digest(log.encode(mandate)))
    log.write(source / "backup.json", log.encode(backup))
    return NS(source=source, private=private, root=root, tip=tip, proof=proof, backup=backup)


@pytest.mark.parametrize("interrupted", [False, True], ids=["recorded", "failed-first-flush"])
def test_private_projection_and_held_stale_replay(evidence, monkeypatch, interrupted):
    e = evidence
    records = e.source / "records"
    if interrupted:
        (records / incident.NAME).unlink()
        with monkeypatch.context() as patch:
            patch.setattr(incident.os, "fsync", Mock(side_effect=OSError("interrupted")))
            with pytest.raises(OSError, match="interrupted"):
                incident.record(records, "open", "a" * 40, dict(status="unknown"))
        assert incident.held(records) and log.read(records / incident.NAME) == b""
    marker = log.read(records / incident.NAME)
    digest = account.export_account(e.private, e.source, SOURCE, SHARED)
    assert account.export_account(e.private, e.source, SOURCE, SHARED) == digest
    socket = e.root / "test"
    reader = object()
    installed = []
    monkeypatch.setattr(database, "_cluster", lambda root, tools: nullcontext((socket, "owner")))
    monkeypatch.setattr(database, "_install", lambda *args: installed.append(args))

    def connect(path, name, user):
        assert (path, name, user) == (socket, "paper", database.READER)
        return nullcontext(reader)

    def check(db, folder, binding, reading, *, history):
        assert db is reader and binding.paper == ACCOUNT and reading is e.tip.reading
        assert history == e.root / "replay/history" and folder == e.root / "account"
        assert log.read(history / f"{DAY}.json") == b"regenerated"
        assert log.read(folder / "records" / GRANT) == b"grant"
        return dict(opening=DAY, approvals=2, orders=4, positions=4)

    monkeypatch.setattr(database, "_connect", connect)
    monkeypatch.setattr(journal, "verify", check)
    result = account.verify_account(e.root, e.private, digest, SHARED, e.tip, TOOLS, source_sha256=SOURCE)
    folder = e.root / "account"
    assert installed == [(socket, "owner", "paper", folder / "paper.dump", TOOLS, e.proof)]
    assert result == dict(status="verified", close=DAY, lineage=e.tip.lineage, shadow="2025-12-26",
                          opening=DAY, approvals=2, orders=4, positions=4, observed=e.backup["observed"],
                          trading_enabled=False, held=True, stale=True, newer_evidence=False, comparison="offline")
    assert {p.name for p in folder.iterdir()} == {"account.json", "mandate.json", "paper.dump", "reviews", "records"}
    manifest = capture.read_json(folder / "account.json")
    assert manifest["source_sha256"] == SOURCE and manifest["shared_sha256"] == SHARED
    assert manifest["backup"] == e.backup and manifest["paper"] == e.proof and "shadow" not in manifest
    assert manifest["evidence"]["records/max-incident.json"] == log.digest(marker)
    assert incident.held(folder / "records") and log.read(folder / "records" / incident.NAME) == marker
    assert log.read(folder / "reviews" / f"capture-{DAY}.json") == b"review"
    assert log.read(folder / "records" / RELEASE / "released-review.json") == b"release"
    assert log.read(e.root / "HOLD") == b"OFFLINE RECOVERY ONLY\n"
    with pytest.raises(FileExistsError):
        account.verify_account(e.root, e.private, digest, SHARED, e.tip, TOOLS)


@pytest.mark.parametrize("fault", ["source", "shared", "close", "lineage", "history", "history-link", "hold",
                                   "review", "incident", "empty-incident", "manual", "extra", "paper", "mandate", "newer"])
def test_conflict_rejected_before_database(evidence, tmp_path, monkeypatch, fault):
    e = evidence
    digest = account.export_account(e.private, e.source, SOURCE, SHARED)
    source, shared = SOURCE, SHARED
    if fault == "source":
        source = "0" * 64
    elif fault == "shared":
        shared = "0" * 64
    elif fault == "close":
        e.tip.reading.session = date(2025, 12, 30)
    elif fault == "lineage":
        e.tip.lineage = "0" * 64
    elif fault == "history":
        log.write(e.root / "replay/history" / f"{DAY}.json", b"changed", cache=True)
    elif fault == "history-link":
        (e.root / "replay/history/2025-12-26.json").symlink_to(f"{DAY}.json")
    elif fault == "hold":
        log.write(e.root / "HOLD", b"cleared", cache=True)
    else:
        # Even a new valid envelope must pass the private evidence checks.
        folder = tmp_path / "changed"
        store.open_into(e.private, digest, folder)
        if fault == "empty-incident":
            log.write(folder / "records" / incident.NAME, b"", cache=True)
        elif fault in ("incident", "manual", "newer"):
            manifest = capture.read_json(folder / "account.json")
            if fault == "newer":
                manifest["backup"]["market"]["due"] = "2025-12-30"
            else:
                manifest["backup"]["stops"][fault] = False if fault == "incident" else 0
            log.write(folder / "account.json", log.encode(manifest), cache=True)
        else:
            path = {"review": f"reviews/capture-{DAY}.json", "extra": "shadow.dump",
                    "paper": "paper.dump", "mandate": "mandate.json"}[fault]
            log.write(folder / path, b"changed", cache=True)
        digest = store.put(e.private, folder)
    monkeypatch.setattr(database, "_cluster", lambda *_: pytest.fail("started unbound account"))
    with pytest.raises(ValueError):
        account.verify_account(e.root, e.private, digest, shared, e.tip, TOOLS, source_sha256=source)


@pytest.mark.parametrize("path", [f"reviews/capture-{DAY}.json", f"records/{GRANT}",
                                  f"records/{RELEASE}/released-review.json"])
def test_only_the_incident_marker_may_be_empty(evidence, path):
    log.write(evidence.source / path, b"", cache=True)
    with pytest.raises(ValueError):
        account.export_account(evidence.private, evidence.source, SOURCE, SHARED)
    assert not list(evidence.private.glob("*.aegis"))


@pytest.mark.parametrize("path", ["reviews/settings.env", "records/extra.json", f"records/{RELEASE}/unrelated.json"])
def test_unreviewed_inputs_never_export(evidence, path):
    e = evidence
    log.write(e.source / path, b"excluded")
    with pytest.raises(ValueError):
        account.export_account(e.private, e.source, SOURCE, SHARED)
    assert not list(e.private.glob("*.aegis"))


def test_account_refuses_shared_storage_and_invalid_provenance(evidence, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o700)
    store.role(shared, "shared", initialize=True)
    with pytest.raises(ValueError):
        account.export_account(shared, evidence.source, SOURCE, SHARED)
    with pytest.raises(ValueError):
        account.export_account(evidence.private, evidence.source, "unverified", SHARED)
    assert not list(shared.glob("*.aegis")) and not list(evidence.private.glob("*.aegis"))


def test_unresolved_intent_survives_detached_paper_only_restore(evidence, monkeypatch):
    e = evidence
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        with _sample(root, monkeypatch) as (settings, _):
            database.capture(root / "database", settings, TOOLS)
        for name in ("paper.dump", "database.json"):
            log.write(e.source / "database" / name, log.read(root / "database" / name), cache=True)
        digest = account.export_account(e.private, e.source, SOURCE, SHARED)
        e.root.rename(root / "restore")
        verify = journal.verify
        seen = []

        def inspect(db, folder, binding, reading, *, history):
            assert db.read_only and db.info.user == database.READER
            seen.extend(db.execute("SELECT result FROM stocker_rebuild.open_intents").fetchall())
            return verify(db, folder, binding, reading, history=history)

        monkeypatch.setattr(journal, "verify", inspect)
        with pytest.raises((ValueError, PaperReadBlocked)):
            account.verify_account(root / "restore", e.private, digest, SHARED, e.tip, TOOLS)
        assert seen == [({"status": "unknown"},)] and not list(root.glob("pg-*"))
