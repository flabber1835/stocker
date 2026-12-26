"""Disposable socket-only PostgreSQL for local Testudo recovery tests."""

from itertools import count
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import psycopg
import pytest


@pytest.fixture
def disposable_databases():
    """Override conftest's TCP fixture for archive tests, including their journal fixture."""
    binary = Path(os.environ["TESTUDO_PG_BIN"])
    with TemporaryDirectory(dir="/tmp", prefix="testudo-") as folder:
        data = Path(folder) / "data"

        def pg(tool, *args):
            subprocess.run([binary / tool, "-D", data, *args], check=True, timeout=60,
                           env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": folder})

        pg("initdb", "--auth-local=peer", "--auth-host=reject", "--locale=C", "-E", "UTF8")
        with (data / "postgresql.conf").open("a") as stream:
            stream.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{folder}'\n")
        pg("pg_ctl", "-l", Path(folder) / "postgres.log", "-w", "start")
        try:
            with psycopg.connect(host=folder, dbname="postgres", autocommit=True) as db:
                assert db.execute("SHOW listen_addresses").fetchone() == ("",)
                names = count()

                def create():
                    name = f"testudo_scratch_{next(names)}"
                    db.execute(f"CREATE DATABASE {name}")
                    return f"host={folder} dbname={name}"

                yield create
        finally:
            pg("pg_ctl", "-m", "fast", "-w", "stop")
