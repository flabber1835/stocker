from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock, patch
from uuid import UUID

import pytest

from deploy import opening_watch, paper_host as host, provision, shadow_host
from stocker_batch import paper_morning, paper_orders
from test_rc1_auto_open import NOW, TODAY
from test_shadow_host import SHA, bundle, command

OWNER = UUID(int=23)
ACCOUNT = UUID(int=90)
PIN = "b" * 64


def authority(state, *, pin=PIN, owner=str(OWNER)):
    data = dict(mode="RC1_PAPER_CONTINUATION_V1", revision=SHA, pin=pin, shadow=owner,
                paper=str(ACCOUNT), bill=str(UUID(int=77)), first=str(TODAY), last=str(TODAY))
    path = state / "paper-automation.json"
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path, data


@pytest.mark.parametrize("fault", ["missing", "duplicate", "extra", "pin", "shadow", "revision", "mode", "owner",
                                   "permissions", "symlink", "linked", "expired", "credentials", "journal"])
def test_disabled_before_any_session(monkeypatch, tmp_path, fault):
    shadow = {"STOCKER_RC1_SHADOW_ACCOUNT": str(OWNER), "STOCKER_PLANNING_DSN": "planning",
              "STOCKER_RC1_DIRECTORY": str(tmp_path / "captures")}
    monkeypatch.setattr(shadow_host, "inspect", lambda *a: (shadow, PIN))
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    start = Mock(return_value={"status": "existing"})
    monkeypatch.setattr(paper_orders, "run_paper_session", start)
    path, data = authority(tmp_path)
    create_bindings(tmp_path)
    # Prove the identical environment reaches the fake session before changing one input.
    with patch.dict(os.environ, {"STOCKER_PAPER_DSN": "another"}):
        assert host.run(tmp_path, tmp_path, SHA, PIN) == {"status": "existing"}
    start.assert_called_once()
    start.reset_mock()
    if fault in {"pin", "revision", "mode", "extra"}:
        path.write_text(json.dumps(data | {fault: "wrong"}))
    if fault == "shadow":
        path.write_text(json.dumps(data | {"shadow": str(UUID(int=24))}))
    if fault == "owner":
        path.write_text(json.dumps(data | {"bill": data["shadow"]}))
    if fault == "missing":
        path.unlink()
    if fault == "duplicate":
        path.write_text('{"pin":"' + PIN + '",' + path.read_text()[1:])
    if fault == "permissions":
        path.chmod(0o644)
    if fault in {"linked", "symlink"}:
        other = path.rename(tmp_path / "other")
        (path.symlink_to if fault == "symlink" else path.hardlink_to)(other)
    if fault == "expired":
        path.write_text(json.dumps(data | {"first": "2026-12-01", "last": "2026-12-09"}))
    if fault in {"credentials", "journal"}:
        create_bindings(tmp_path, fault)
    with patch.dict(os.environ, {"STOCKER_PAPER_DSN": "another"}):
        result = host.run(tmp_path, tmp_path, SHA, PIN)
    assert result["status"] == "blocked"
    start.assert_not_called()


def create_bindings(state, fault=None):
    dsn = f"postgresql://rc1_paper@/paper?host={state}/socket"
    market = dict.fromkeys(shadow_host.BINDINGS, "synthetic")
    market["STOCKER_ALPACA_PAPER_ACCOUNT_ID"] = str(ACCOUNT if fault != "credentials" else OWNER)
    paper = dict(STOCKER_PAPER_DSN=dsn, STOCKER_PAPER_COORDINATOR_DSN="other" if fault == "journal" else dsn)
    for name, fields in [("market", market), ("paper", paper)]:
        path = state / (name + ".env")
        path.write_text("".join(f"{k}={v}\n" for k, v in fields.items()))
        path.chmod(0o600)


def test_separate_staging_private_journal_and_revocation(tmp_path, monkeypatch, capsys):
    binaries = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (binaries / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    release = bundle(tmp_path, binaries)
    state, units, staged = tmp_path / "db", tmp_path / "units", tmp_path / "separate"
    provision.provision(binaries, state)
    shadow_host.stage(release, state, SHA, units)
    assert not list(units.glob("*opening*"))
    host.stage(release, state, SHA, staged)
    assert not (state / "paper-automation.json").exists()
    watch = tmp_path / "monitor"
    monkeypatch.setattr(host, "RELEASE", release)
    assert host.main(["stage-watch", SHA, str(state), str(watch)]) == 0
    assert len(list(units.iterdir())) == 18 and len(list(staged.iterdir())) == len(list(watch.iterdir())) == 2
    assert {p.suffix for p in units.glob("stocker-rc1-backup-check.*")} == {".service", ".timer"}
    timer, service = staged / "stocker-rc1-opening.timer", staged / "stocker-rc1-opening.service"
    assert "Persistent=false" in timer.read_text() and "09:32:00 America/New_York" in timer.read_text()
    assert "Restart=no" in service.read_text() and "OnFailure=stocker-rc1-alert.service" in service.read_text()
    shadow, pin = shadow_host.inspect(release, state, SHA)
    assert command(service)[-4:] == ["run", SHA, str(state), pin]
    guard = watch / "stocker-rc1-opening-watch.service"
    assert command(guard)[-4:] == ["watch", SHA, str(state), pin]
    assert "RestrictAddressFamilies=AF_UNIX" in guard.read_text()
    assert "OnFailure=stocker-rc1-alert.service" in guard.read_text()
    if shutil.which("systemd-analyze") and Path("/usr/bin/logger").exists():
        subprocess.run(["systemd-analyze", "verify", "--man=no", *units.iterdir(), timer, service,
                        *watch.iterdir()], check=True)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    assert host.run(release, state, SHA, pin)["status"] == "blocked"
    policy, data = authority(state, pin=pin, owner=shadow["STOCKER_RC1_SHADOW_ACCOUNT"])
    control = [binaries / "pg_ctl", "-D", state / "data", "-w"]
    subprocess.run([*control, "-l", state / "test.log", "start"], check=True)
    try:
        # No market credentials or broker path for this local check.
        with monkeypatch.context() as monitor:
            monitor.setattr(host, "run", Mock(side_effect=AssertionError))
            monitor.setattr(paper_morning, "utcnow", lambda: NOW + timedelta(days=3))
            assert host.main(["watch", SHA, str(state), pin]) == 1
            assert "opening needs review" in capsys.readouterr().err
            monitor.setattr(opening_watch, "check", lambda *_: opening_watch.RestartRequired(TODAY))
            assert host.main(["watch", SHA, str(state), pin]) == 1
            assert capsys.readouterr().err == f"RC1 sales verified for {TODAY}. Supervised restart required.\n"
        create_bindings(state)

        def guarded(db, client, planning, mandate, authorize, build):
            assert planning == shadow["STOCKER_PLANNING_DSN"] and client.account_id == ACCOUNT
            assert set(os.environ) == shadow_host.BINDINGS | {"STOCKER_RC1_DIRECTORY"}
            assert os.environ["STOCKER_RC1_DIRECTORY"] == str(state / "captures")
            assert build is host.rc1_paper_inputs.build
            assert authorize(db) == mandate
            with db.transaction(force_rollback=True):
                db.execute("REVOKE UPDATE ON stocker_rebuild.paper_plan_approvals FROM rc1_paper")
                with pytest.raises(host.PaperReadBlocked):
                    authorize(db)
            assert authorize(db) == mandate
            config = state / "shadow.env"
            original = config.read_text()
            config.write_text(original.replace(data["shadow"], str(ACCOUNT)))
            with pytest.raises(host.PaperReadBlocked):
                authorize(db)
            config.write_text(original)
            policy.unlink()
            with pytest.raises(host.PaperReadBlocked):
                authorize(db)
            return dict(status="verified", filled=0, account=str(ACCOUNT), extra="secret")

        with patch.dict(os.environ, {"PGHOSTADDR": "invalid"}):
            callback = Mock(side_effect=guarded)
            monkeypatch.setattr(host.rc1_auto_open, "opening", callback)
            assert host.run(release, state, SHA, pin) == dict(status="verified", filled=0)
            callback.assert_called_once()
            assert not os.environ
            assert host.run(release, state, SHA, pin)["status"] == "blocked"
            authority(state, pin=pin, owner=data["shadow"])
            callback.side_effect = RuntimeError("secret")
            assert host.run(release, state, SHA, pin) == dict(status="unknown", reason="RC1_REVIEW_REQUIRED")
    finally:
        subprocess.run([*control, "-m", "fast", "stop"], check=True)
