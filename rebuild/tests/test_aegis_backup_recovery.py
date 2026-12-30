"""Independent pins, exact replay, source boundaries and fail-closed reporting."""

from contextlib import nullcontext
from datetime import date, datetime, timezone
import fcntl
import gzip
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_backup import capture, journal, observer, recovery, run
from stocker_batch import aegis_journal as log


def test_keyless_staging_and_exclusive_runs(tmp_path, monkeypatch):
    lock = tmp_path / "private"
    monkeypatch.setattr(run, "LOCK_DIR", lock)
    monkeypatch.setattr(run.envelope, "STAGE", tmp_path)
    with run._exclusive(), pytest.raises(BlockingIOError):
        with run._exclusive():
            pytest.fail("overlapping run")
    assert lock.stat().st_mode == 0o40700 and not list(lock.iterdir())
    with pytest.raises(ValueError):
        run.execute(["init-key"])
    assert not list(lock.iterdir())
    assert run._archive(str(tmp_path / "fetch-abc.aegis")) == tmp_path / "fetch-abc.aegis"
    (tmp_path / "alias.aegis").symlink_to(lock)
    for path in ("relative.aegis", tmp_path / "alias.aegis", tmp_path / "child/file.aegis",
                 tmp_path / "name.gpg", tmp_path / "../other.aegis"):
        with pytest.raises(ValueError):
            run._archive(str(path))
    lock.chmod(0o755)
    with pytest.raises(ValueError):
        with run._exclusive():
            pytest.fail("public lock directory")


def test_seal_and_drill_without_any_key(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "LOCK_DIR", tmp_path / "lock")
    monkeypatch.setattr(run.envelope, "STAGE", tmp_path)
    monkeypatch.setattr(run, "_reserve", lambda *_: None)

    def collect(source):
        source.mkdir(mode=0o700)
        log.write(source / "record", b"original")
        return dict(close="2026-12-29", lineage="a" * 64, stops={"held": False})

    def verify(root, folder, compare):
        assert not compare and log.read(folder / "record") == b"original"
        return dict(status="verified")

    monkeypatch.setattr(capture, "collect", collect)
    monkeypatch.setattr(recovery, "_verify", verify)
    path = tmp_path / "backup.aegis"
    result = run.execute(["seal", str(path)])
    assert result["status"] == "sealed" and path.read_bytes().startswith(b"AEGIS-BACKUP/1\noriginal")
    assert run.execute(["drill", str(path), result["sha256"]]) == {"status": "verified"}
    assert not list(run.LOCK_DIR.iterdir())


def test_no_live_reads_when_destination_exists_or_storage_is_low(tmp_path, monkeypatch):
    destination = tmp_path / "test.aegis"
    monkeypatch.setattr(run.shutil, "disk_usage", lambda p: NS(free=1024))
    monkeypatch.setattr(capture, "collect", lambda *_: pytest.fail("source locked"))
    with pytest.raises(ValueError):
        run._seal(destination)
    destination.write_bytes(b"prior")
    monkeypatch.setattr(run.shutil, "disk_usage", lambda p: NS(free=1 << 40))
    with pytest.raises(ValueError):
        run._seal(destination)
    assert destination.read_bytes() == b"prior"


def test_scope_of_incident_evidence_and_review_release(tmp_path, monkeypatch):
    base = tmp_path / "source"
    base.mkdir(mode=0o700)
    work = base / "paper-state"
    work.mkdir(mode=0o700)
    monkeypatch.setattr(capture.daily, "BASE", base)
    monkeypatch.setattr(capture.daily, "WORK", work)
    monkeypatch.setattr(capture.host.timer, "WORK", work)
    release = base / ("max-incident-evidence-" + "1" * 12)
    release.mkdir(mode=0o700)
    log.write(base / "max-incident.json", b"{}")
    log.write(release / "released-close-20261229.json", b"{}")
    log.write(base / ("max-consumed-" + "a" * 64 + ".json"), b"{}")
    for path in (work / "HOLD", work / "ATTENTION", base / "paper.env", base / "max-consumed-abc.json",
                 release / "private.json", release / "secret.env"):
        log.write(path, b"must not export")
    stops = capture._stops()
    assert stops == dict(incident=True, attention=True, manual=True)
    capture._evidence(tmp_path / "out", stops)
    exported = [p.read_bytes() for p in (tmp_path / "out").rglob("*") if p.is_file()]
    assert exported == [b"{}"] * 3


def test_mandate_requires_recurring_pinned_pair(tmp_path):
    data = dict(mode=journal.host.RECURRING, revision=journal.switch.PAPER, app=journal.switch.PAPER_APP,
                collector="f" * 64, paper=str(UUID(int=1)), bill=str(UUID(int=2)),
                first=str(journal.host.DAY), last=None, cash="124999.68")
    path = tmp_path / "mandate.json"
    log.write(path, log.encode(data))
    pin = log.digest(log.read(path))
    mandate = journal.mandate(tmp_path, pin)
    assert mandate.recurring and mandate.paper == UUID(int=1)
    with pytest.raises(ValueError):
        journal.mandate(tmp_path, "0" * 64)
    for change in (dict(app="0" * 64), dict(mode="LIVE"), dict(bill=data["paper"]), dict(override=True)):
        log.write(path, log.encode(data | change), cache=True)
        with pytest.raises(ValueError):
            journal.mandate(tmp_path, log.digest(log.read(path)))


def _close(folder):
    folder.mkdir(mode=0o700)
    for name in ("status.json", "identity.json"):
        log.write(folder / name, b"{}")
    for item in ("context", "history"):
        (folder / item).mkdir(mode=0o700)
        log.write(folder / item / "2026-12-29.json", b"proof")
    for item in ("latest.gz", "previous.gz", "pending.gz"):
        log.write(folder / item, b"x" * 64 + gzip.compress(b"state"))


@pytest.mark.parametrize("fault", ["latest.gz", "previous.gz", "pending.gz", "identity.json", "status.json",
                                   "history/2026-12-29.json", "context/2026-12-29.json", "context/extra.json"])
def test_every_replayed_byte_matters(tmp_path, fault):
    source, replay = tmp_path / "source", tmp_path / "replay"
    _close(source)
    _close(replay)
    recovery._match(source, replay)
    wrong = b"x" * 64 + gzip.compress(b"another state") if fault.endswith(".gz") else b"unexpected"
    log.write(source / fault, wrong, cache=True)
    with pytest.raises(ValueError):
        recovery._match(source, replay)


def test_stale_and_missed_opening_are_separate_from_newer_inputs():
    day = date(2025, 12, 30)
    prior = date(2025, 12, 29)
    morning = datetime(2025, 12, 30, 16, 20, tzinfo=timezone.utc)
    evening = datetime(2025, 12, 31, 1, 10, tzinfo=timezone.utc)
    assert not recovery._stale(morning, NS(session=prior), str(day))
    assert recovery._stale(morning, NS(session=prior), str(prior))
    assert recovery._stale(evening, NS(session=prior), str(day))
    assert not recovery._stale(evening, NS(session=day), str(day))


def test_market_proves_receipts_even_with_a_lagging_shadow(monkeypatch, tmp_path):
    day, prior = date(2026, 12, 29), date(2026, 12, 28)
    row = dict(identity="a"*64, due=str(day), close=str(prior), captured=True, pin="c"*64, inputs="d"*64)
    monkeypatch.setattr(recovery.ops, "_read", lambda *a: (recovery.service._Pin.model_validate(row), {}))
    receipts = {prior: "aa", day: "bb"}
    index = {f"daily/{d}.json": sha for d, sha in receipts.items()}
    monkeypatch.setattr(recovery.ops, "evidence", lambda *a: index)
    assert not recovery._market(tmp_path, dict(market=row), receipts, day)
    assert recovery._market(tmp_path, dict(market=row), receipts, prior)
    index[f"daily/{prior}.json"] = "cc"
    with pytest.raises(ValueError):
        recovery._market(tmp_path, dict(market=row), receipts, day)


def test_archive_failures_are_fenced_and_never_start_replay(monkeypatch, tmp_path):
    roots = []

    def broken(*args):
        root = args[-1].parent
        roots.append(root)
        assert log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n"
        raise ValueError("bad archive")

    monkeypatch.setattr(recovery.envelope, "open_into", broken)
    monkeypatch.setattr(recovery, "_verify", lambda *a: pytest.fail("replay"))
    with pytest.raises(ValueError, match="bad archive"):
        recovery.drill(tmp_path / "archive", "bad", compare=True)
    assert len(roots) == 1 and not roots[0].exists()


@pytest.mark.parametrize("held,stale,newer", [(True, False, False), (False, True, False),
                                               (False, False, True), (False, False, False)])
def test_broker_is_opt_in_and_requires_current_clean_evidence(tmp_path, monkeypatch, held, stale, newer):
    folder = tmp_path / "evidence"
    _close(folder)
    log.write(tmp_path / "HOLD", b"OFFLINE RECOVERY ONLY\n")
    for name in ("seed.json.gz", "initial-actions.json"):
        log.write(folder / name, b"stub")
    day = date(2026, 12, 29)
    meta = dict(close=str(day), lineage="abc", observed="2026-12-30T01:00:00+00:00", stops=dict(manual=held),
                mandate="pin", market=dict(close="2026-12-28"))
    monkeypatch.setattr(recovery, "_metadata", lambda _: meta)
    monkeypatch.setattr(journal, "mandate", lambda *a: NS(bill=1))
    monkeypatch.setattr(recovery.database, "restored", lambda *a, **k: nullcontext(("shadow", "isolated")))
    monkeypatch.setattr(recovery.daily.testudo_ingest, "sessions", lambda _: {day: "receipt"})
    monkeypatch.setattr(recovery, "_market", lambda *a: newer)
    monkeypatch.setattr(recovery.cold, "build", lambda *a, **k: (NS(reading="tip", lineage="abc"), None))
    monkeypatch.setattr(recovery, "_match", lambda *a: None)
    monkeypatch.setattr(journal, "verify", lambda *a: dict(opening=str(day)))
    monkeypatch.setattr(recovery, "_stale", lambda *a: stale)
    monkeypatch.setattr(recovery.capture, "read_json", lambda _: {"previous": "prior"})
    monkeypatch.setattr(recovery.daily, "_observation", lambda *a: "obs")
    monkeypatch.setattr(recovery.pins, "_assemble", lambda *a: "assembled")
    calls = []
    monkeypatch.setattr(observer, "check", lambda db, *a: calls.append(db))
    result = recovery._verify(tmp_path, folder, False)
    assert not calls and result["comparison"] == "offline" and result["trading_enabled"] is False
    assert (result["held"], result["stale"], result["newer_evidence"]) == (held, stale, newer)
    if held or stale or newer:
        with pytest.raises(ValueError):
            recovery._verify(tmp_path, folder, True)
        assert not calls
    else:
        assert recovery._verify(tmp_path, folder, True)["comparison"] == "matched"
        assert calls == ["isolated"]


def test_retained_extract_needs_independent_lineage_and_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery.daily, "BASE", tmp_path / "isolated")
    archive = tmp_path / "archive.aegis"
    source = tmp_path / "source"
    tmp_path.chmod(0o700)
    source.mkdir(mode=0o700)
    log.write(source / "proof", b"original evidence")
    digest = recovery.envelope.seal(source, archive)
    target = tmp_path / ("recovered-max-" + digest)

    def verify(root, folder, compare):
        assert not compare and log.read(root / "HOLD") and log.read(folder / "proof") == b"original evidence"
        return dict(status="verified", lineage="f"*64, trading_enabled=False)

    monkeypatch.setattr(recovery, "_verify", verify)
    with pytest.raises(ValueError):
        recovery.extract(archive, digest, "a" * 64)
    assert not target.exists()
    result = recovery.extract(archive, digest, "f" * 64)
    assert not result["trading_enabled"] and result["status"] == "retained"
    assert log.read(target / "HOLD") == log.read(target / "payload/HOLD")
    assert log.read(target / "payload/evidence/proof") == b"original evidence"
    assert json.loads(log.read(target / "verified.json"))["sha256"] == digest
    with pytest.raises(ValueError):
        recovery.extract(archive, digest, "f" * 64)


def test_no_cleanup_under_an_unconfirmed_server(tmp_path, monkeypatch):
    path = tmp_path / "isolated"
    path.mkdir(mode=0o700)
    monkeypatch.setattr(recovery, "mkdtemp", lambda **kw: str(path))
    with recovery._scratch() as root:
        (root / "pg-unconfirmed").mkdir()
    assert (path / "pg-unconfirmed").is_dir() and (path / "HOLD").is_file()


def test_observer_rejects_wrong_database_before_broker(monkeypatch):
    monkeypatch.setattr(observer, "_current", lambda *a: pytest.fail("entered comparison"))
    for db in (NS(read_only=False), NS(read_only=True, info=NS(user="rc1_paper"))):
        with pytest.raises(ValueError):
            observer.check(db, None, None, None)


def test_observation_bracket_and_no_submissions(monkeypatch):
    binding = NS(paper=UUID(int=1))
    db = NS(read_only=True, info=NS(user=observer.database.READER))
    reading = NS(session=date(2026, 12, 29), next_open=date(2026, 12, 30))
    events = []
    client = NS(account_id=binding.paper, open_orders=lambda: [],
                request=lambda *a, **kw: pytest.fail("broker request"))
    monkeypatch.setattr(observer.database, "_proof", lambda db, kind: "pin")
    monkeypatch.setattr(observer.paper_snapshot, "client_for", lambda *a: client)
    monkeypatch.setattr(observer.host.paper.testudo_rehearsal, "_clock", lambda *a: events.append("clock"))

    def current(*args):
        assert args[-1] == "pin"
        events.append("current")
        return "changed" if len(events) > 1 else "original"

    def observe(restored, broker, mandate, close, *, preflight):
        assert restored is db and preflight and mandate is binding
        events.append("observe")
        with pytest.raises(observer.host.PaperReadBlocked):
            broker.request("/v2/orders", order={"unreachable": True})
        return NS(account=NS(account=binding.paper), multiplier=1), None

    monkeypatch.setattr(observer, "_current", current)
    monkeypatch.setattr(observer.aegis_continuation, "observe", observe)
    with pytest.raises(ValueError):
        observer.check(db, binding, NS(reading=reading), "pin")
    assert events == ["current", "clock", "observe", "clock", "current"]


def test_skip_reserved_window_before_lock(monkeypatch):
    monkeypatch.setattr(capture.daily, "_guard", lambda: None)
    monkeypatch.setattr(capture.paper_snapshot, "reserved", lambda now: True)
    monkeypatch.setattr(capture.ops, "_lock", lambda *a, **kw: pytest.fail("contended with an opening"))
    with pytest.raises(ValueError):
        with capture.guarded():
            pytest.fail("reserved")


def test_wrong_collector_identity_stops_capture(monkeypatch, tmp_path):
    settings = (NS(recurring=True), {}, None, None, {"application_sha256": "app"}, "pin", None)
    monkeypatch.setattr(capture.daily, "BASE", tmp_path)
    monkeypatch.setattr(capture.host, "_settings", lambda *a, **kw: settings)
    monkeypatch.setattr(capture, "read_json", lambda _: {"app": capture.switch.PAPER_APP})
    monkeypatch.setattr(capture.host.timer, "units", lambda *a, **kw: {})
    monkeypatch.setattr(capture.aegis_timer, "units", lambda *a: {})
    for identity in ("other", "pin"):
        monkeypatch.setattr(capture.host.shadow_host, "inspect", lambda *a, **kw: ({}, identity))
        if identity == "pin":
            assert capture._settings("mandate") == settings
        else:
            with pytest.raises(ValueError):
                capture._settings("mandate")


def test_preserve_the_testudo_publication_window_and_writer(tmp_path):
    for hour in (0, 2, 4, 22):
        assert capture._reserved(datetime(2026, 12, 30, hour, 5, tzinfo=timezone.utc))
    for hour, minute in ((16, 20), (1, 10)):
        assert not capture._reserved(datetime(2026, 12, 30, hour, minute, tzinfo=timezone.utc))
    tmp_path.chmod(0o700)
    path = tmp_path / ".writer.lock"
    log.write(path, b"")
    with path.open("rb") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            with capture._archive_reader(tmp_path):
                pytest.fail("contested writer")
    with capture._archive_reader(tmp_path):
        assert log.read(path) == b""
