"""Linux shadow task boundaries, no real database, provider, broker or service."""

from contextlib import nullcontext
from datetime import date, datetime
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import testudo_host as host

SEED = date(2026, 11, 25)
FRIDAY = date(2026, 11, 27)
MONDAY = date(2026, 11, 30)
DUE = datetime.fromisoformat("2026-11-30T21:45:00Z")
IDENTITY = dict(origin="a"*64, candidate="b"*64, seed=str(SEED))


def test_due_uses_real_close_plus_capture_delay():
    for stamp, expected in (("2026-11-26T22:00:00Z", SEED), ("2026-11-27T18:44:59Z", SEED),
                            ("2026-11-27T18:45:00Z", FRIDAY), ("2026-11-29T14:00:00Z", FRIDAY),
                            ("2026-11-30T21:44:59Z", FRIDAY), ("2026-11-30T21:45:00Z", MONDAY),
                            ("2026-07-06T20:45:00Z", date(2026, 7, 6))):
        assert host._due(datetime.fromisoformat(stamp)) == expected
    with pytest.raises(ValueError):
        host._due(datetime(2026, 11, 30))


def put(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)


@pytest.fixture
def installed(monkeypatch, tmp_path):
    base = tmp_path
    base.chmod(0o700)
    state, work = base / "state", base / "research/shadow-2016"
    for path in (state, state / "captures", state / "captures/daily", work.parent, work, work / "vault"):
        path.mkdir(mode=0o700)
    config = dict(trading_enabled=False, revision="0a1c5525d" + "0"*31, application_sha256="c"*64)
    put(base / "testudo.json", config)
    put(work / "identity.json", IDENTITY)
    for day in (FRIDAY, MONDAY):
        put(state / "captures/daily" / f"{day}.json", {})
    collector = f"postgresql://rc1_shadow@/planning?host={state}/socket"
    journal = collector.replace("/planning?", "/testudo_shadow?")
    shadow = dict(STOCKER_PLANNING_DSN=collector)
    ctx = SimpleNamespace(base=base, state=state, work=work, config=config, shadow=shadow, closed=SEED,
                          advances=[], journal=journal, collector=collector, backup=Mock(), health=Mock(return_value=()),
                          boundary=b"{}", retained={}, connections=[], operations=[])

    def connect(dsn, **options):
        assert options == dict(autocommit=True, passfile="/dev/null", connect_timeout=5)
        assert dsn in (collector, journal)
        ctx.connections.append(dsn)
        return nullcontext(SimpleNamespace(dsn=dsn))

    def sync(db, reader, captures, *, due, receipt):
        assert db.dsn == journal and not db.read_only and captures == state / "captures"
        ctx.operations.append("ingest")
        return ctx.retained

    def read(db, *, compact=False, **pins):
        assert db.dsn == journal and pins == dict(origin=IDENTITY["origin"], candidate=IDENTITY["candidate"])
        ctx.operations.append("compact" if compact else "full")
        ctx.read_only = db.read_only
        key = IDENTITY["origin"] if ctx.closed == SEED else "d"*64
        tip = SimpleNamespace(state=SimpleNamespace(signals=SimpleNamespace(session=ctx.closed)), key=key)
        return SimpleNamespace(tip=tip, checkpoint=b"checkpoint", history=b"history", links=b"links",
                               boundary=ctx.boundary, origin=IDENTITY["origin"])

    def advance(db, source, captures, *, due, **pins):
        assert not db.read_only and captures == state / "captures"
        assert read(db, compact=True, **pins).tip.state.signals.session < due
        if source is None:
            assert ctx.closed == SEED or ctx.closed in ctx.retained
            receipt = ctx.retained[due]
        else:
            assert source.read_only and source.dsn == collector
            receipt = sha256((captures / "daily" / f"{due}.json").read_bytes()).hexdigest()
        ctx.advances.append(due)
        ctx.closed = due
        ctx.boundary = json.dumps(dict(session=str(due), receipt=receipt)).encode()
        return due

    for key in tuple(host.os.environ):
        if key.startswith("PG"):
            monkeypatch.delenv(key)
    ctx.roll = SimpleNamespace(read=read, advance=advance, identity_warnings=Mock(return_value=()))
    monkeypatch.setattr(host, "_BASE", base)
    monkeypatch.setattr(host, "_runtime", lambda: None)
    monkeypatch.setattr(host.testudo_ingest, "sync", sync)
    monkeypatch.setattr(host.testudo_ingest, "sessions", lambda db: ctx.retained)
    monkeypatch.setattr(host, "_dependencies", lambda: (ctx.roll, ctx))
    def inspect(*args, expected_application):
        host.require(expected_application == "c"*64)
        return shadow, "unused"
    monkeypatch.setattr(host.shadow_host, "inspect", inspect)
    monkeypatch.setattr(host.release_digest, "application", lambda release: "c"*64)
    monkeypatch.setattr(host.psycopg, "connect", connect)
    return ctx


def test_replay_resumes_at_first_missing_receipt_then_retries_are_quiet(installed):
    ctx = installed
    early = datetime.fromisoformat("2026-11-26T16:00:00Z")
    assert host.run("check", early)["status"] == "seed-only"
    missing = ctx.state / "captures/daily" / f"{FRIDAY}.json"
    missing.unlink()
    assert host.run("close", DUE)["alerts"] == [
        "TESTUDO_CAPTURE_MISSING", "TESTUDO_CLOSE_STALE", "TESTUDO_OWNER_REVIEW_REQUIRED"]
    assert not ctx.advances
    put(missing, {})
    assert host.run("close", DUE)["status"] == "ok"
    assert host.run("close", DUE)["close"] == str(MONDAY)
    assert ctx.advances == [FRIDAY, MONDAY]


def test_timer_reports_owner_hold_and_identity_warnings(installed):
    ctx = installed
    ctx.roll.advance = Mock(side_effect=host.PlanningRefused("TESTUDO_OWNER_REVIEW_REQUIRED", "private"))
    assert host.run("close", DUE)["alerts"] == ["TESTUDO_CLOSE_STALE", "TESTUDO_OWNER_REVIEW_REQUIRED"]
    assert ctx.closed == SEED and "recovery_sha256" not in ctx.roll.advance.call_args.kwargs
    ctx.roll.identity_warnings.return_value = ("TESTUDO_ISSUER_UNRESOLVED", "TESTUDO_DIVIDEND_IDENTITY_MISSING")
    assert host.run("check", DUE)["alerts"] == [
        "TESTUDO_CLOSE_STALE", "TESTUDO_DIVIDEND_IDENTITY_MISSING", "TESTUDO_ISSUER_UNRESOLVED"]
    ctx.roll.identity_warnings.return_value = ("private",)
    with pytest.raises(ValueError):
        host.run("check", DUE)


def test_retention_precedes_a_failed_strategy_read_and_is_independent_of_trading(installed):
    ctx = installed
    ctx.roll.read = Mock(side_effect=ValueError("bad strategy checkpoint"))
    with pytest.raises(ValueError, match="bad strategy"):
        host.run("close", DUE)
    assert ctx.operations == ["ingest"] and ctx.connections == [ctx.journal]


def test_database_only_replay_without_collector_files_and_compact_status(installed):
    ctx = installed
    captures = ctx.state / "captures"
    for day in (FRIDAY, MONDAY):
        ctx.retained[day] = host._receipt(captures, day)
        (captures / "daily" / f"{day}.json").unlink()
    (captures / "daily").rmdir()
    captures.rmdir()
    assert host.run("close", DUE)["status"] == "ok"
    assert ctx.advances == [FRIDAY, MONDAY] and ctx.operations[:2] == ["ingest", "compact"]
    assert host.run("check", DUE)["status"] == "ok"
    assert "full" not in ctx.operations and ctx.operations.count("ingest") == 1
    host.run("backup", DUE)
    assert ctx.operations[-1] == "full" and ctx.collector not in ctx.connections


def test_ingest_reader_released_before_replay(installed, monkeypatch):
    marker = Mock()
    original = installed.roll.read

    def acquire(db, reader, captures, **kwargs):
        reader().close = marker
        return installed.retained

    def checked(*args, **kwargs):
        marker.assert_called_once_with()
        return original(*args, **kwargs)

    monkeypatch.setattr(host.testudo_ingest, "sync", acquire)
    installed.roll.read = checked
    assert host.run("close", DUE)["status"] == "ok"


def test_file_conflict_with_database_prevents_progress(installed):
    ctx = installed
    ctx.retained[FRIDAY] = "a"*64
    assert host.run("close", DUE)["alerts"] == ["TESTUDO_CAPTURE_CHANGED", "TESTUDO_CLOSE_STALE"]
    assert not ctx.advances and ctx.collector not in ctx.connections
    ctx.retained[MONDAY] = "b"*64
    assert host.run("backup", DUE)["alerts"] == ["TESTUDO_CAPTURE_CHANGED", "TESTUDO_CLOSE_STALE"]
    ctx.backup.assert_not_called()


def test_behind_journal_still_backs_up_and_check_reports_missing_data(installed):
    ctx = installed
    (ctx.state / "captures/daily" / f"{MONDAY}.json").unlink()
    assert host.run("close", DUE)["close"] == str(FRIDAY)
    assert host.run("backup", DUE)["status"] == "alert"
    assert ctx.read_only and ctx.advances == [FRIDAY]
    saved = ctx.backup.call_args.kwargs
    assert saved["close"] == FRIDAY and saved["due"] == MONDAY and saved["checkpoint"] == b"checkpoint"
    assert saved["journal_dsn"] == ctx.journal and saved["collector_dsn"] == ctx.collector
    ctx.health.return_value = ("TESTUDO_BACKUP_MISSING",)
    assert host.run("check", DUE)["alerts"] == [
        "TESTUDO_BACKUP_MISSING", "TESTUDO_CAPTURE_MISSING", "TESTUDO_CLOSE_STALE"]
    assert ctx.read_only and len(ctx.advances) == 1


@pytest.mark.parametrize("action", ["close", "backup", "check"])
def test_recheck_current_close_and_never_export_changed_receipt(installed, action):
    ctx = installed
    assert host.run("close", DUE)["status"] == "ok"
    path = ctx.state / "captures/daily" / f"{MONDAY}.json"
    put(path, {"changed": True})
    assert host.run(action, DUE)["alerts"] == ["TESTUDO_CAPTURE_CHANGED"]
    path.unlink()
    assert host.run(action, DUE)["alerts"] == ["TESTUDO_CAPTURE_MISSING"]
    assert ctx.advances == [FRIDAY, MONDAY] and not ctx.backup.called
    path.symlink_to(ctx.state / "captures/daily" / f"{FRIDAY}.json")
    with pytest.raises(ValueError):
        host.run(action, DUE)


def test_conflicting_prior_blocks_progress_and_concurrent_collection_cannot_report_success(installed):
    ctx = installed
    assert host.run("close", datetime.fromisoformat("2026-11-27T19:00:00Z"))["status"] == "ok"
    put(ctx.state / "captures/daily" / f"{FRIDAY}.json", {"changed": True})
    assert host.run("close", DUE)["alerts"] == ["TESTUDO_CAPTURE_CHANGED", "TESTUDO_CLOSE_STALE"]
    assert ctx.advances == [FRIDAY]
    put(ctx.state / "captures/daily" / f"{FRIDAY}.json", {})
    assert host.run("close", DUE)["status"] == "ok"
    ctx.backup.side_effect = lambda *a, **kw: put(ctx.state / "captures/daily" / f"{MONDAY}.json", {"late": 1})
    assert host.run("backup", DUE)["alerts"] == ["TESTUDO_CAPTURE_CHANGED"]


@pytest.mark.parametrize("fault", ["trading", "automation", "permissions", "identity", "socket", "revision",
                                    "digest", "ambient", "future", "jump"])
def test_wrong_host_or_inconsistent_update_fails_closed(installed, monkeypatch, fault):
    ctx = installed
    if fault == "trading":
        put(ctx.base / "testudo.json", dict(ctx.config, trading_enabled=0))
    if fault == "automation":
        (ctx.state / "paper-automation.json").symlink_to(ctx.state / "missing")
    if fault == "permissions":
        ctx.work.chmod(0o755)
    if fault == "identity":
        put(ctx.work / "identity.json", dict(IDENTITY, candidate="bad"))
    if fault == "socket":
        ctx.shadow["STOCKER_PLANNING_DSN"] = "postgresql://wrong"
    if fault == "revision":
        put(ctx.base / "testudo.json", dict(ctx.config, revision="d"*40))
    if fault == "digest":
        put(ctx.base / "testudo.json", dict(ctx.config, application_sha256="d"*64))
    if fault == "ambient":
        monkeypatch.setenv("PGSERVICE", "unexpected")
    if fault == "future":
        ctx.closed = date(2026, 12, 1)
    if fault == "jump":
        ctx.roll.advance = lambda *args, **kwargs: MONDAY
    with pytest.raises(ValueError):
        host.run("close", DUE)
    assert not ctx.advances


def test_competing_task_and_unsanitized_failures_cannot_publish(installed, capsys, monkeypatch):
    with host._locked(installed.work), pytest.raises(BlockingIOError):
        host.run("close", DUE)
    monkeypatch.setattr(host.os, "umask", Mock())
    monkeypatch.setattr(host.sys, "argv", ["runner", "close"])
    monkeypatch.setattr(host, "run", Mock(side_effect=RuntimeError("private")))
    assert host.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "alert" and report["alerts"] == ["TESTUDO_JOB_FAILED"]
    assert report["operation"] == "close" and report["elapsed_ms"] >= 0 and report["peak_kib"] > 0
    assert "private" not in str(report)
    host.os.umask.assert_called_once_with(0o077)


def test_worker_pin_and_revision_both_checked(tmp_path):
    label = "e" * 40
    package = tmp_path / ("weekend-" + label)
    package.mkdir(mode=0o700)
    (package / "rebuild").mkdir()
    revision, pin = package / "REVISION", package / "APP_SHA256"
    revision.write_text(label)
    pin.write_text(host.release_digest.application(package))
    for f in (revision, pin):
        f.chmod(0o600)
    host._worker(package)
    revision.write_text("a" * 40)
    with pytest.raises(ValueError):
        host._worker(package)
    revision.write_text(label)
    (package / "rebuild/extra.py").write_text("changed")
    with pytest.raises(ValueError):
        host._worker(package)
