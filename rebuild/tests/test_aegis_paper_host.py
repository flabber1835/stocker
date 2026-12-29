"""Test the isolated first opening without a broker, user services or durable journal."""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import aegis_paper_host as host, aegis_paper_timer as timer
from stocker_batch.alpaca_paper import client_from_environment

REV = "abc12345" * 5
ACCOUNT = UUID(int=103)
BILL = UUID(int=104)
START = "2026-12-29"
MANDATE = host.paper.Mandate(ACCOUNT, BILL, host.DAY, host.DAY, Decimal("124999.68"))
DATABASE = ("paper", "rc1_paper", "", True, "off", "on", "on", "on", True)


def test_dated_timers_have_one_open_no_restart_and_no_catchup():
    pin = "b" * 64
    rendered = timer.units(REV, pin)
    assert len(rendered) == 6
    expected = {
        "preflight": ["2026-12-28 17,19,21,23:45:00", "2026-12-29 08:45:00", "2026-12-29 09:20:00"],
        "open": ["2026-12-29 09:32:00"],
        "recover": ["2026-12-29 09:47:00", "2026-12-29 10:05:00"],
    }
    for action, times in expected.items():
        name = f"aegis-max-paper-{action}"
        service = rendered[name + ".service"].decode("ascii").splitlines()
        schedule = rendered[name + ".timer"].decode("ascii").splitlines()
        assert "Persistent=false" in schedule and "AccuracySec=1s" in schedule
        assert f"Unit={name}.service" in schedule and "WantedBy=timers.target" in schedule
        assert [s for s in schedule if s.startswith("On")] == [
            f"OnCalendar={t} America/New_York" for t in times]
        assert "ConditionUser=stocker-testudo" in service and "Restart=no" in service
        assert "After=stocker-rc1-db.service" in service and "Requires=stocker-rc1-db.service" in service
        assert "UMask=0077" in service and "NoNewPrivileges=yes" in service and "LimitCORE=0" in service
        assert not [s for s in service if s.startswith(("Environment", "PassEnvironment"))]
        assert [s for s in service if s.startswith("OnFailure")] == ["OnFailure=testudo-attention.service"]
        command, = [s for s in service if s.startswith("Exec")]
        assert command.startswith("ExecStart=/usr/bin/env -i ")
        assert command.split()[-6:] == [str(timer.RUNTIME), "-IB",
                                       f"{timer.BASE}/paper-{REV}/rebuild/deploy/aegis_paper_host.py",
                                       action, REV, pin]


@pytest.mark.parametrize("invalid", [None, b"f" * 64, "f" * 63, "A" * 64, "e" * 63 + "%", REV + "\n", "../"])
def test_timer_inputs(invalid):
    with pytest.raises(ValueError):
        timer.units(REV, invalid)
    with pytest.raises(ValueError):
        timer.units(invalid, "b" * 64)


@pytest.mark.parametrize("action,when,ok", [
    ("open", "2026-12-28T14:32", False), ("open", "2026-12-29T14:31:59", False),
    ("open", "2026-12-29T14:32", True), ("open", "2026-12-29T14:45", False),
    ("open", "2026-12-30T14:32", False), ("recover", "2026-12-29T14:32", False),
    ("recover", "2026-12-29T14:47", True), ("recover", "2026-12-29T21:00", False),
    ("preflight", "2026-12-28T20:59", False), ("preflight", "2026-12-28T22:45", True),
    ("preflight", "2026-12-29T14:20", True), ("preflight", "2026-12-29T14:30", False),
])
def test_session_clock(monkeypatch, action, when, ok):
    monkeypatch.setattr(host.paper_morning, "utcnow", lambda: datetime.fromisoformat(when).replace(tzinfo=timezone.utc))
    with nullcontext() if ok else pytest.raises(host.PaperReadBlocked, match="AEGIS_WINDOW_CLOSED"):
        host._window(action)


def write(path, text):
    path.write_text(text)
    path.chmod(0o600)
    return path


@pytest.fixture
def install(monkeypatch):
    # The fake Unix socket only supplies filesystem metadata. No connections are made.
    with TemporaryDirectory() as root, socket.socket(socket.AF_UNIX) as sock:
        base = Path(root)
        work = base / "paper-state"
        state = base / "state"
        collector = base / "release-0a1c5525d"
        release = base / f"paper-{REV}"
        monkeypatch.setattr(timer, "BASE", base)
        monkeypatch.setattr(timer, "WORK", work)
        monkeypatch.setattr(host, "STATE", state)
        monkeypatch.setattr(host.testudo_host, "_BASE", base)
        monkeypatch.setattr(host, "_runtime", lambda _: None)
        for directory in (work, state, collector, release, release / "rebuild", state / "data",
                          state / "socket", state / "captures", state / "captures/reviews"):
            directory.mkdir(mode=0o700)
        sock.bind(str(state / "socket/.s.PGSQL.5432"))
        write(collector / "REVISION", host.COLLECTOR)
        write(state / "initialized", "")
        write(state / "data/PG_VERSION", "16")
        write(base / "testudo.json", json.dumps(dict(revision=host.COLLECTOR, application_sha256="d" * 64,
                                                    trading_enabled=False, certified_for_trading=False)))
        journal = f"postgresql://rc1_paper@/paper?host={state}/socket"
        planning = f"postgresql://rc1_shadow@/planning?host={state}/socket"
        write(state / "shadow.env", f"STOCKER_PLANNING_DSN={planning}\nSTOCKER_RC1_DIRECTORY={state}/captures\n"
              f"STOCKER_RC1_SHADOW_ACCOUNT={UUID(int=105)}\n")
        write(state / "paper.env", f"STOCKER_PAPER_DSN={journal}\nSTOCKER_PAPER_COORDINATOR_DSN={journal}\n")
        write(state / "market.env", f"STOCKER_ALPACA_PAPER_ACCOUNT_ID={ACCOUNT}\n"
              "STOCKER_ALPACA_PAPER_SECRET_KEY=private\nSTOCKER_ALPACA_PAPER_KEY_ID=private\n")
        write(release / "REVISION", REV)
        app = host.release_digest.application(release)
        write(release / "APP_SHA256", app)
        data = dict(mode="AEGIS_MAX_PAPER_FIRST_V1", revision=REV, app=app, collector="c" * 64,
                    paper=str(ACCOUNT), bill=str(BILL), first=START, last=START, cash="124999.68")
        policy = write(work / "mandate.json", json.dumps(data))
        pin = sha256(policy.read_bytes()).hexdigest()
        db = NS(info=NS(host=str(state / "socket"), server_version=160003),
                execute=lambda q: NS(fetchone=lambda: DATABASE))
        observed = []
        close = object()

        @contextmanager
        def locked(day, bill, *, recovery):
            assert (day, bill) == (host.DAY, BILL) and "STOCKER_ALPACA_PAPER_SECRET_KEY" not in os.environ
            observed.append("recovery" if recovery else "lock")
            yield close
            assert "STOCKER_ALPACA_PAPER_SECRET_KEY" not in os.environ
            observed.append("unlock")

        def session(dsn, callback, *, supervised, wait_for_lock):
            assert supervised is True and wait_for_lock is False and dsn == journal
            assert set(os.environ) == host.shadow_host.BINDINGS | {"STOCKER_RC1_DIRECTORY"}
            observed.append("session")
            client = client_from_environment()
            client._request = Mock(return_value="reply")
            return callback(db, client)

        def inspect(where, directory, rev, *, expected_application):
            assert (where, directory, rev, expected_application) == (collector, state, host.COLLECTOR, "d" * 64)
            return host.shadow_host.settings(state / "shadow.env"), "c" * 64

        monkeypatch.setattr(host.shadow_host, "inspect", inspect)
        monkeypatch.setattr(host.source, "locked", locked)
        monkeypatch.setattr(host.source, "current", Mock())
        monkeypatch.setattr(host.paper_orders, "run_paper_session", session)
        monkeypatch.setattr(host, "_window", lambda action: None)
        monkeypatch.setattr(host.rc1_paper_check, "planning_guard", lambda *a: nullcontext())
        monkeypatch.setattr(host.disputes, "approval_lock", lambda *a: nullcontext())
        monkeypatch.setattr(host.disputes, "paper_held", lambda *a: False)
        monkeypatch.setattr(host.rc1_approval, "_journal", lambda *a: None)
        yield NS(data=data, policy=policy, pin=pin, state=state, work=work, release=release,
                 observed=observed, planning=planning, close=close, db=db)


def test_premature_activation_or_bound_journal_held(install, monkeypatch):
    x = install
    assert host.run("check", REV, x.pin) == dict(status="checked", opening=START)
    assert x.observed == ["session"]
    monkeypatch.setattr(host.rc1_approval, "_journal", lambda *a: (ACCOUNT,))
    assert host.run("check", REV, x.pin)["status"] == "blocked"
    monkeypatch.setattr(host.rc1_approval, "_journal", lambda *a: None)
    monkeypatch.setattr(host.disputes, "paper_held", lambda *a: True)
    assert host.run("check", REV, x.pin)["status"] == "blocked"
    host.source.current.assert_not_called()


def test_fenced_worker_refuses_before_session_but_qualification_can_check(install):
    x = install
    (timer.BASE / "max-switch.pending").touch()
    for action in ("open", "preflight", "recover"):
        assert host.run(action, REV, x.pin) == dict(status="blocked", reason="AEGIS_INSTALL_HELD")
    assert not x.observed
    assert host._settings(REV, x.pin)[0] == MANDATE
    assert host.run("check", REV, x.pin) == dict(status="checked", opening=START)


@pytest.mark.parametrize("fault", ["duplicate", "mode", "last", "cash", "extra", "bill", "pin", "permissions", "cluster",
                                   "hardlink", "symlink", "hold", "application", "rc1", "market", "dsn", "enabled"])
def test_fail_before_source_lock_or_session(install, fault):
    x = install
    assert host._settings(REV, x.pin)[0] == MANDATE
    path = x.policy
    if fault in {"mode", "last", "cash", "extra", "bill"}:
        write(path, json.dumps(x.data | {fault: str(ACCOUNT)}))
    if fault == "cluster":
        write(path, json.dumps(x.data | {"collector": "b" * 64}))
    if fault == "duplicate":
        write(path, '{"first":"2026-12-29",' + path.read_text()[1:])
    if fault == "permissions":
        path.chmod(0o644)
    if fault in {"hardlink", "symlink"}:
        other = path.rename(x.work / "other")
        (path.hardlink_to if fault == "hardlink" else path.symlink_to)(other)
    if fault == "hold":
        (x.work / "HOLD").symlink_to("missing")
    if fault == "application":
        write(x.release / "rebuild/changed", "unexpected")
    if fault == "rc1":
        write(x.state / "paper-automation.json", "{}")
    if fault == "market":
        market = x.state / "market.env"
        write(market, market.read_text().replace(str(ACCOUNT), str(BILL)))
    if fault == "dsn":
        paper = x.state / "paper.env"
        write(paper, paper.read_text().replace("rc1_paper", "rc1_shadow"))
    if fault == "enabled":
        cfg = x.state.parent / "testudo.json"
        write(cfg, cfg.read_text().replace("false", "true"))
    pin = "0" * 64 if fault == "pin" else sha256(path.read_bytes()).hexdigest()
    assert host.run("open", REV, pin) == dict(status="blocked", reason="AEGIS_INSTALL_HELD")
    assert not x.observed


@pytest.mark.parametrize("action,worker", [("preflight", "preflight"), ("recover", "recover"), ("open", "opening")])
def test_lock_binding_lookup_only_and_redaction(install, monkeypatch, action, worker):
    x = install
    env = dict(os.environ)

    def work(db, client, mandate, authorize, close, collector):
        assert db is x.db and close is x.close and collector == x.planning
        assert authorize(db) == mandate == MANDATE
        assert client.request("/v2/account") == "reply"
        if action != "open":
            with pytest.raises(host.PaperReadBlocked, match="AEGIS_LOOKUP_ONLY"):
                client.request("/v2/orders", order={})
            client._request.assert_called_once()
        x.observed.append(action)
        return dict(status=host.SUCCESS[action], exposure="0.625", private="private",
                    account=str(ACCOUNT), reason="private")

    monkeypatch.setattr(host.paper, worker, work)
    result = host.run(action, REV, x.pin)
    expected = dict(status=host.SUCCESS[action], opening=START)
    assert result == (expected | dict(exposure="0.625") if action == "preflight" else expected)
    assert x.observed == ["recovery" if action == "recover" else "lock", "session", action, "unlock"]
    assert dict(os.environ) == env
    assert host.source.current.call_count == 2
    host.source.current.assert_called_with(x.close, recovery=action == "recover")


@pytest.mark.parametrize("fault", ["revoked", "credentials", "journal", "source", "fence", "incident"])
def test_dispatch_rechecks_authority(install, monkeypatch, fault):
    x = install

    def attempt(db, client, mandate, authorize, close, collector):
        assert authorize(db) == mandate
        if fault == "revoked":
            (x.work / "HOLD").touch()
        if fault == "incident":
            (timer.BASE / "max-incident.json").symlink_to("missing")
        if fault == "fence":
            (timer.BASE / "max-switch.pending").symlink_to("missing")
        if fault == "credentials":
            market = x.state / "market.env"
            write(market, market.read_text().replace("private", "changed"))
        if fault == "journal":
            db.execute = lambda q: NS(fetchone=lambda: DATABASE[:-1] + (False,))
        if fault == "source":
            host.source.current.side_effect = ValueError("private")
        authorize(db)
        pytest.fail("continued after losing authority")

    monkeypatch.setattr(host.paper, "opening", attempt)
    assert host.run("open", REV, x.pin) == dict(status="blocked", reason="RC1_AUTOMATION_HELD", opening=START)
    assert "STOCKER_ALPACA_PAPER_SECRET_KEY" not in os.environ


def test_review_required_no_exception_leak_and_no_success_after_partial_recovery(install, monkeypatch, capsys):
    monkeypatch.setattr(host.paper, "recover", Mock(return_value=dict(status="reconciled", private="private")))
    assert host.main(["recover", REV, install.pin]) == 1
    assert json.loads(capsys.readouterr().out) == dict(status="reconciled", opening=START)
    assert (timer.BASE / "max-incident.json").is_file()


def test_unexpected_opening_error_remains_unknown(install, monkeypatch, capsys):
    monkeypatch.setattr(host.paper, "opening", Mock(side_effect=RuntimeError("private")))
    assert host.main(["open", REV, install.pin]) == 1
    assert json.loads(capsys.readouterr().out) == dict(status="unknown", reason="AEGIS_REVIEW_REQUIRED")
    assert host.main(["private"]) == 1
    assert "private" not in capsys.readouterr().out


@pytest.mark.parametrize("stop", ["paper-state/HOLD", "max-incident.json"])
def test_hold_allows_claim_observation_only(install, monkeypatch, stop):
    x = install
    (timer.BASE / stop).touch()

    def inspect(db, client, mandate, authorize, close, collector, *, held):
        assert held is True and authorize(db) == MANDATE
        with pytest.raises(host.PaperReadBlocked, match="AEGIS_LOOKUP_ONLY"):
            client.request("/v2/orders", order={})
        return dict(status="unknown", reason="AEGIS_HELD_ORDER_OBSERVED", broker_status="filled",
                    proposed=3, purchases=2, filled=1, unknown_orders=1, private="private")

    monkeypatch.setattr(host.paper, "recover", inspect)
    for action in ("open", "check", "preflight"):
        assert host.run(action, REV, x.pin)["status"] == "blocked"
    assert not x.observed
    assert host.run("recover", REV, x.pin) == dict(
        status="unknown", opening=START, reason="AEGIS_HELD_ORDER_OBSERVED", broker_status="filled",
        proposed=3, purchases=2, filled=1, unknown_orders=1)
    assert x.observed == ["recovery", "session", "unlock"]
    held = host._settings(REV, x.pin, held=True)
    with pytest.raises(ValueError):
        host._session("open", REV, x.pin, held, x.close, held=True)


def test_report_preserves_overdue_count_above_order_bound():
    report = host._report("recover", dict(status="blocked", pending_payments=101,
                                         earliest_payment="2026-12-28", purchases=101))
    assert report["pending_payments"] == 101 and report["earliest_payment"] == "2026-12-28"
    assert "purchases" not in report
