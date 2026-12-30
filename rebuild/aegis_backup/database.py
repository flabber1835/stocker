"""PostgreSQL 16 snapshot and detached, data-only verification for invested Max."""

from contextlib import contextmanager
from hashlib import file_digest
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import tempfile

import psycopg

from deploy import aegis_daily, aegis_paper_host, rc1_database as rc1, rc1_files as files, shadow_host
from deploy.rc1_files import require
from stocker_batch import disputes, execution, paper_coordination, postgres, testudo_evidence
from stocker_batch.json_fields import unique_keys


TABLES = {"paper": rc1.TABLES["paper"],
          "shadow": {"testudo_evidence.days": (1, "session receipt_sha256 digest observation")}}
SCHEMAS = {"paper": "stocker_rebuild", "shadow": "testudo_evidence"}
DATABASES = {"paper": "paper", "shadow": "testudo_shadow"}
USERS = {"paper": "rc1_paper", "shadow": "rc1_shadow"}
SOCKET = aegis_paper_host.STATE / "socket"
HEADER = "database.json"
READER = "max_backup_reader"


def _run(binary, *args, source=subprocess.DEVNULL, output=subprocess.DEVNULL, reading=False):
    require(binary.is_absolute() and binary.resolve(strict=True) == binary)
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C", PGPASSFILE="/dev/null")
    if reading:
        env["PGOPTIONS"] = "-c default_transaction_read_only=on -c lock_timeout=5s"
    result = subprocess.run([binary, *args], env=env, stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                            timeout=600, check=False)
    if result.returncode:
        raise ValueError(f"Backup tool failed: {binary.name}")


@contextmanager
def _connect(socket, name, user, *, readonly=True):
    shadow_host.private(socket, files.DIRECTORY)
    require(not any(k.startswith("PG") for k in os.environ))
    options = "-c statement_timeout=120000 -c lock_timeout=5000"
    if readonly:
        options += " -c default_transaction_read_only=on"
    with psycopg.connect(host=str(socket), port=5432, dbname=name, user=user, passfile=os.devnull,
                         connect_timeout=5, autocommit=True, options=options) as db:
        db.read_only = readonly
        require(160000 <= db.info.server_version < 170000 and db.info.host == str(socket)
                and db.execute("""
                    SELECT current_database(), current_user, current_setting('listen_addresses'),
                           inet_server_addr() IS NULL, current_setting('transaction_read_only'),
                           current_setting('server_encoding'), datcollate
                      FROM pg_database WHERE datname=current_database()
                """).fetchone() == (name, user, "", True, "on" if readonly else "off", "UTF8", "C"))
        yield db


def _sequence(db):
    last, called = db.execute(f"SELECT last_value, is_called FROM {rc1.SEQUENCE}").fetchone()
    return dict(last_value=last, is_called=called)


def _proof(db, kind):
    result = {}
    if kind == "paper":
        rc1._schema(db, "paper")
        result["sequence"] = _sequence(db)
    else:
        require(db.execute("""
            SELECT c.relname, c.relkind::text, c.relrowsecurity,
                   ARRAY(SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid=c.oid
                         AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum)
            FROM pg_class c WHERE c.relnamespace='testudo_evidence'::regnamespace
              AND c.relkind NOT IN ('i','I')
        """).fetchall() == [("days", "r", False, TABLES["shadow"]["testudo_evidence.days"][1].split())])
    result["tables"] = {name: rc1._table(db, name, spec).model_dump() for name, spec in TABLES[kind].items()}
    return result


def _dump(folder, binaries, db, kind):
    snapshot, = db.execute("SELECT pg_export_snapshot()").fetchone()
    meta = _proof(db, kind)
    path = folder / f"{kind}.dump"
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        _run(binaries / "pg_dump", "--format=custom", "--data-only", "--no-password",
             "--no-owner", "--no-privileges", "--schema", SCHEMAS[kind], "--snapshot", snapshot,
             "--host", db.info.host, "--port", "5432", "--username", db.info.user,
             "--dbname", db.info.dbname, reading=True, output=out)
        os.fsync(out.fileno())
    return dict(meta, sha256=files.fingerprint(path).sha256)


def capture(folder: Path, settings, binaries: Path):
    """Caller holds the daily writer. Take the PAPER and review locks before both snapshots."""
    socket = SOCKET
    require(settings[2] == f"postgresql://rc1_paper@/paper?host={socket}"
            and aegis_daily.DSN == f"postgresql://rc1_shadow@/testudo_shadow?host={socket}")
    if not os.path.lexists(folder):
        shadow_host.private(folder.parent, files.DIRECTORY)
        folder.mkdir(mode=0o700)
    shadow_host.private(folder, files.DIRECTORY)
    require(not any(folder.iterdir()))
    with (_connect(socket, DATABASES["paper"], USERS["paper"]) as paper,
          _connect(socket, DATABASES["shadow"], USERS["shadow"]) as shadow):
        require(paper.execute("SELECT pg_try_advisory_lock(%s,%s)", postgres.ACCOUNT_LOCK).fetchone() == (True,))
        for key in (disputes.LOCAL_REPORT_LOCK, disputes.REVIEW_LOCK):
            require(paper.execute("SELECT pg_try_advisory_lock_shared(%s,%s)", key).fetchone() == (True,))
        with paper.transaction(), shadow.transaction():
            for db in (paper, shadow):
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            require(paper.execute("SELECT account_id FROM stocker_rebuild.paper_account").fetchall()
                    == [(settings[0].paper,)])
            meta = dict(version=1, paper=_dump(folder, binaries, paper, "paper"),
                        shadow=_dump(folder, binaries, shadow, "shadow"))
            require(_sequence(paper) == meta["paper"]["sequence"])
    with (folder / HEADER).open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(postgres.canonical_json(meta))
        out.flush()
        os.fsync(out.fileno())
    files.sync(folder)
    return meta


@contextmanager
def _cluster(parent, binaries):
    shadow_host.private(parent, files.DIRECTORY)
    require(os.getuid() != 0)
    root = Path(tempfile.mkdtemp(prefix="pg-", dir=parent))
    data = root / "data"
    owner = pwd.getpwuid(os.getuid()).pw_name
    ctl = (binaries / "pg_ctl", "-D", data, "-w")
    try:
        require(re.fullmatch(r"[a-zA-Z0-9_./-]+", str(root)) and len(str(root)) < 90
                and re.fullmatch(r"[a-zA-Z0-9_-]+", owner))
        _run(binaries / "initdb", "-D", data, "--auth-local=peer", "--auth-host=reject",
             "--locale=C", "--encoding=UTF8", "--data-checksums")
        with (data / "postgresql.auto.conf").open("a") as config:
            config.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{root}'\nport = 5432\n")
        auth = data / "pg_hba.conf"
        auth.write_text(f"local all {READER} peer map=max_read\n" + auth.read_text())
        with (data / "pg_ident.conf").open("a") as mapping:
            mapping.write(f"\nmax_read {owner} {READER}\n")
        _run(*ctl, "-l", root / "postgres.log", "start")
        with _connect(root, "postgres", owner, readonly=False) as db:
            require(db.execute("SHOW data_directory").fetchone() == (str(data),))
            db.execute(f"CREATE ROLE {READER} LOGIN NOINHERIT")
            db.execute(f"ALTER ROLE {READER} SET default_transaction_read_only=on")
            for name in DATABASES.values():
                db.execute(f"CREATE DATABASE {name}")
        yield root, owner
    finally:
        if (data / "postmaster.pid").exists():
            _run(*ctl, "-m", "fast", "stop")
        require(root.resolve() == root and not os.path.lexists(data / "postmaster.pid"))
        shutil.rmtree(root)


def _load(db, kind, stream, meta):
    """Only reviewed statements reach the server. Never execute SQL emitted by pg_restore."""
    headers = {f"COPY {table} ({', '.join(columns.split())}) FROM stdin;\n".encode(): table
               for table, (_, columns) in TABLES[kind].items()}
    sequence = None
    for line in stream:
        if line.startswith(b"COPY "):
            require(line in headers)
            table = headers.pop(line)
            fields = ",".join(TABLES[kind][table][1].split())
            with db.cursor() as cursor, cursor.copy(f"COPY {table} ({fields}) FROM STDIN") as copy:
                for row in stream:
                    if row == b"\\.\n":
                        break
                    copy.write(row)
                else:
                    raise ValueError("Truncated COPY data")
        elif line.startswith(b"SELECT pg_catalog.setval("):
            require(kind == "paper" and sequence is None)
            seq = meta["sequence"]
            require(type(seq["last_value"]) is int and type(seq["is_called"]) is bool)
            sequence = (seq["last_value"], seq["is_called"])
            expected = f"SELECT pg_catalog.setval('{rc1.SEQUENCE}', {sequence[0]}, {str(sequence[1]).lower()});\n"
            require(line == expected.encode())
        else:
            require(line == b"\n" or line.startswith((b"--", b"SET ", b"\\restrict ", b"\\unrestrict ",
                                                     b"SELECT pg_catalog.set_config(")))
    require(not headers and (sequence is not None) == (kind == "paper"))
    if sequence is not None:
        db.execute(f"SELECT pg_catalog.setval('{rc1.SEQUENCE}',%s,%s)", sequence)


def _install(root, owner, kind, path, binaries, meta):
    with (_connect(root, DATABASES[kind], owner, readonly=False) as db, db.transaction(),
          rc1._binary(path) as archive, tempfile.TemporaryFile(dir=root) as decoded):
        require(db.execute("SHOW data_directory").fetchone() == (str(root / "data"),))
        require(file_digest(archive, "sha256").hexdigest() == meta["sha256"])
        archive.seek(0)
        _run(binaries / "pg_restore", "--data-only", "--no-owner", "--no-privileges", "--file=-",
             source=archive, output=decoded)
        decoded.seek(0)
        modules = (postgres, execution, paper_coordination) if kind == "paper" else (testudo_evidence,)
        for module in modules:
            module.initialize(db)
        _load(db, kind, decoded, meta)
        expected = {k: v for k, v in meta.items() if k != "sha256"}
        require(postgres.canonical_json(_proof(db, kind)) == postgres.canonical_json(expected))
        schema = SCHEMAS[kind]
        db.execute(f"GRANT USAGE ON SCHEMA {schema} TO {READER}")
        db.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {READER}")
        db.execute(f"GRANT SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {READER}")


def _header(folder, *, shadow_only=False):
    shadow_host.private(folder, files.DIRECTORY)
    if not shadow_only:
        require({p.name for p in folder.iterdir()} == {HEADER, "paper.dump", "shadow.dump"})
    with rc1._binary(folder / HEADER) as src:
        meta = json.loads(src.read(65537), object_pairs_hook=unique_keys)
        require(src.tell() <= 65536 and meta["version"] == 1
                and {"version", "shadow"} <= meta.keys() <= {"version", "paper", "shadow"}
                and (shadow_only or "paper" in meta))
    return meta


@contextmanager
def detached(folder: Path, binaries: Path, scratch: Path):
    """Load each authenticated dump only at its own verification stage."""
    with _cluster(scratch, binaries) as (root, owner):
        def reader(kind):
            meta = _header(folder, shadow_only=kind == "shadow")
            _install(root, owner, kind, folder / f"{kind}.dump", binaries, meta[kind])
            return _connect(root, DATABASES[kind], READER)

        yield reader


@contextmanager
def restored(folder: Path, binaries: Path, *, scratch: Path | None = None):
    """Caller authenticated the enclosing generation. Yield only disposable, read-only connections."""
    meta = _header(folder)
    for kind in TABLES:
        require(files.fingerprint(folder / f"{kind}.dump").sha256 == meta[kind]["sha256"])
    with _cluster(scratch or folder, binaries) as (root, owner):
        for kind in TABLES:
            _install(root, owner, kind, folder / f"{kind}.dump", binaries, meta[kind])
        with (_connect(root, DATABASES["shadow"], READER) as shadow,
              _connect(root, DATABASES["paper"], READER) as paper):
            yield shadow, paper
