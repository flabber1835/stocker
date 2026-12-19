import os
from pathlib import Path
import subprocess
import sys

import psycopg
import pytest

from deploy import shadow_host
from deploy.provision import provision


def test_existing_target_is_never_reinitialized(tmp_path):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    tool = binaries / "postgres"
    tool.write_text("#!/bin/sh\necho 'postgres (PostgreSQL) 16.0'\n")
    tool.chmod(0o700)
    existing = tmp_path / "data"
    existing.mkdir()
    with pytest.raises(FileExistsError):
        provision(binaries, existing)
    assert not list(existing.iterdir())
    link = tmp_path / "other"
    link.symlink_to(existing)
    with pytest.raises(ValueError):
        provision(binaries, link / "new")


def test_real_restart_and_journal_separation(tmp_path):
    binaries = Path(os.environ.get("STOCKER_TEST_PG_BIN", "/usr/lib/postgresql/16/bin"))
    if not (binaries / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    root = tmp_path / "db"
    script = Path(__file__).resolve().parents[1] / "deploy" / "provision.py"
    subprocess.run([sys.executable, "-I", "-B", script, binaries, root], check=True,
                   env={"PGHOSTADDR": "127.0.0.1", "PGPORT": "1", "STOCKER_PAPER_DSN": "invalid"})
    assert (root / "initialized").exists()
    assert not (root / "data/postmaster.pid").exists()
    assert (root / "shadow.env").stat().st_mode & 0o777 == 0o600

    def ctl(*args):
        subprocess.run([binaries / "pg_ctl", "-D", root / "data", "-w", *args], check=True,
                       env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})

    ctl("-l", root / "postgres.log", "start")
    try:
        for name in ("shadow", "paper"):
            settings = (root / f"{name}.env").read_text()
            assert "ALPACA" not in settings
            dsn = settings.split("'")[1]
            with psycopg.connect(dsn) as db:
                assert db.execute("SHOW listen_addresses").fetchone() == ("",)
                assert db.execute("SHOW is_superuser").fetchone() == ("off",)
                assert db.execute("SHOW data_checksums").fetchone() == ("on",)
                assert db.execute("SHOW logging_collector").fetchone() == ("on",)
                assert db.execute("SHOW log_rotation_age").fetchone() == ("1h",)
                assert db.execute("SHOW log_rotation_size").fetchone() == ("0",)
                assert db.execute("SHOW log_truncate_on_rotation").fetchone() == ("on",)
                assert db.execute("SHOW log_timezone").fetchone() == ("UTC",)
                assert (root / "data/current_logfiles").read_text().startswith("stderr log/rc1-")
                assert not shadow_host._log_warning(root)
                assert all(p.stat().st_mode & 0o777 == 0o600 for p in (root / "data/log").iterdir())
                assert db.execute("SELECT to_regclass('stocker_rebuild.close_runs') IS NOT NULL").fetchone()[0]
                simulated = db.execute("SELECT to_regnamespace('stocker_sim') IS NOT NULL").fetchone()[0]
                assert simulated == (name == "shadow")
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(dsn, dbname="planning" if name == "paper" else "paper")
    finally:
        ctl("-m", "fast", "stop")


def test_size_warning_neither_reads_nor_changes_logs(tmp_path):
    folder = tmp_path / "data/log"
    folder.mkdir(mode=0o700, parents=True)
    startup = tmp_path / "postgres.log"
    startup.touch()
    assert shadow_host._log_warning(tmp_path)
    hourly = folder / "rc1-0-00.log"
    hourly.touch()
    assert not shadow_host._log_warning(tmp_path)
    with hourly.open("wb") as log:
        log.truncate(64 * 1024**2)
    assert shadow_host._log_warning(tmp_path)
    assert hourly.stat().st_size == 64 * 1024**2
    hourly.rename(folder / "preserved")
    hourly.symlink_to(startup)
    assert shadow_host._log_warning(tmp_path)
