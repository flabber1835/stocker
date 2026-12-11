from contextlib import ExitStack
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest


@pytest.fixture
def disposable_databases():
    server_dsn = os.environ["STOCKER_TEST_DATABASE_URL"]
    with psycopg.connect(server_dsn, autocommit=True) as server, ExitStack() as cleanup:
        def create():
            name = f"stocker_offline_test_{uuid4().hex}"
            identifier = sql.Identifier(name)
            server.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
            cleanup.callback(server.execute, sql.SQL("DROP DATABASE {}").format(identifier))
            return make_conninfo(server_dsn, dbname=name)

        yield create


@pytest.fixture
def disposable_database(disposable_databases):
    return disposable_databases()
