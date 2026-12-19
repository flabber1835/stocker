import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from uuid import uuid4

import psycopg
import pytest

from deploy import provision, shadow_host as host


SHA = "e" * 40
DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def test_shared_template_expansion_changes_only_the_four_fields(tmp_path):
    template = tmp_path / "example.service"
    template.write_text("@RELEASE@/@STATE@ @SHA@ @PIN@ @STATE@\n$@ $1\n")
    assert host.render_unit(template, Path("package"), Path("private"), SHA, "pin") == (
        f"package/private {SHA} pin private\n$@ $1\n")


def command(unit, key="ExecStart"):
    line, = (s for s in unit.read_text().splitlines() if s.startswith(key + "="))
    return shlex.split(line.split("=", 1)[1])


def bundle(tmp_path, binaries):
    release = tmp_path / "release"
    release.mkdir(mode=0o700)
    (release / "REVISION").write_text(SHA)
    (release / "runtime/pg16").mkdir(parents=True)
    (release / "runtime/pg16/bin").symlink_to(binaries)
    (release / ".venv/bin").mkdir(parents=True)
    (release / ".venv/bin/python").symlink_to(sys.executable)
    shutil.copytree(DEPLOY, release / "rebuild/deploy")
    return release


def test_bindings_are_data_and_stay_private(tmp_path):
    path = tmp_path / "market.env"
    path.write_text("KEY='$(false)'\n")
    path.chmod(0o600)
    assert host.settings(path) == {"KEY": "$(false)"}
    path.chmod(0o644)
    with pytest.raises(ValueError):
        host.settings(path)
    path.chmod(0o600)
    path.write_text("KEY=value\nKEY=value\n")
    with pytest.raises(ValueError):
        host.settings(path)
    link = tmp_path / "redirect"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        host.settings(link)


def test_private_database_start(tmp_path, monkeypatch):
    binaries = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (binaries / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    release = bundle(tmp_path, binaries)
    root = tmp_path / "db"
    provision.provision(binaries, root)
    units = tmp_path / "units"
    host.stage(release, root, SHA, units)
    db = units / "stocker-rc1-db.service"
    assert "inventory" in command(units / "stocker-rc1-inventory.service")
    assert "12:30:00 America/New_York" in (units / "stocker-rc1-inventory.timer").read_text()
    check = command(db, "ExecStartPre")
    start = command(db)
    repair = command(units / "stocker-rc1-repair.service")
    assert repair[-5:] == [str(release / ".venv/bin/python"), str(release / "rebuild/deploy/shadow_host.py"),
                           SHA, str(root), check[-1]]
    assert "23:40:00 America/New_York" in (units / "stocker-rc1-repair.timer").read_text()
    run = command(units / "stocker-rc1-shadow.service")
    assert not (root / "data/postmaster.pid").exists()
    with pytest.raises(FileExistsError):
        host.stage(release, root, SHA, units)
    with pytest.raises(ValueError):
        host.stage(release, root, "a" * 40, tmp_path / "bad")
    if shutil.which("systemd-analyze") and Path("/usr/bin/logger").exists():
        subprocess.run(["systemd-analyze", "verify", "--man=no", *units.iterdir()], check=True)

    with monkeypatch.context() as patch:
        read = subprocess.check_output

        def another_cluster(args, **opts):
            result = read(args, **opts)
            if args[0].name == "pg_controldata":
                return "Database system identifier: 0\nData page checksum version: 1\n"
            return result

        patch.setattr(subprocess, "check_output", another_cluster)
        assert host.inspect(release, root, SHA)[1] != check[-1]

    shadow = root / "shadow.env"
    original = shadow.read_text()
    account = host.settings(shadow)["STOCKER_RC1_SHADOW_ACCOUNT"]
    for changed in (original.replace(account, str(uuid4())), original + "STOCKER_PAPER_DSN='secret'\n",
                    original.replace("/planning?", "/paper?")):
        shadow.write_text(changed)
        denied = subprocess.run(check, capture_output=True)
        assert denied.returncode == 1 and b"secret" not in denied.stderr
    shadow.write_text(original)
    config = root / "data/postgresql.conf"
    previous = config.read_text()
    for change in ("listen_addresses = '*'", "unix_socket_directories = '/tmp'", "fsync = off"):
        config.write_text(previous + change + "\n")
        assert subprocess.run(check).returncode == 1
    config.write_text(previous)
    assert not (root / "data/postmaster.pid").exists()

    # A stand-in checks exactly what reaches the supervisor, without an online request.
    package = release / "rebuild/stocker_batch"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "rc1_schedule.py").write_text(
        "from enum import Enum\n"
        "class Mode(Enum):\n"
        "    AUTOMATIC = 'run'\n"
        "def run_job(env, mode):\n"
        "    assert mode is Mode.AUTOMATIC\n"
        "    assert len(env) == 6 and env['STOCKER_ALPACA_PAPER_KEY_ID'] == 'synthetic'\n"
        "    assert 'STOCKER_PAPER_DSN' not in env and 'PGHOSTADDR' not in env\n"
        "    return 0\n")
    # The stand-in changes the application. Require fresh staging for this bundle.
    assert subprocess.run(check).returncode == 1
    revised = tmp_path / "revised"
    host.stage(release, root, SHA, revised)
    db = revised / "stocker-rc1-db.service"
    check, start = command(db, "ExecStartPre"), command(db)
    run = command(revised / "stocker-rc1-shadow.service")
    subprocess.run(check, check=True)
    market = root / "market.env"
    market.write_text("STOCKER_PAPER_DSN='secret'\n")
    market.chmod(0o600)
    assert subprocess.run(run).returncode == 1
    market.write_text("".join(f"{key}='synthetic'\n" for key in host.BINDINGS))
    subprocess.run(check, check=True)
    subprocess.run(start, check=True, timeout=90)
    try:
        with psycopg.connect(host.settings(shadow)["STOCKER_PLANNING_DSN"]) as conn:
            assert conn.execute("SHOW listen_addresses").fetchone() == ("",)
            assert conn.execute("SELECT current_database(), current_user").fetchone() == ("planning", "rc1_shadow")
        subprocess.run(run, check=True, env={"STOCKER_PAPER_DSN": "wrong", "PGHOSTADDR": "127.0.0.1"})
    finally:
        subprocess.run([binaries / "pg_ctl", "-D", root / "data", "-m", "fast", "-w", "stop"],
                       env={"PATH": "/usr/bin:/bin"}, check=True)
