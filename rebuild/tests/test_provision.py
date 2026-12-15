import os
from pathlib import Path
import subprocess
import sys

import psycopg
import pytest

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
                assert db.execute("SELECT to_regclass('stocker_rebuild.close_runs') IS NOT NULL").fetchone()[0]
                simulated = db.execute("SELECT to_regnamespace('stocker_sim') IS NOT NULL").fetchone()[0]
                assert simulated == (name == "shadow")
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(dsn, dbname="planning" if name == "paper" else "paper")
    finally:
        ctl("-m", "fast", "stop")
