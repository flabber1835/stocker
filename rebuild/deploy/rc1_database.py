"""Data-only, local PostgreSQL 16 snapshots of a provisioned RC1 installation."""

from contextlib import contextmanager
from datetime import date
from hashlib import file_digest, sha256
import os
from pathlib import Path
import stat
import subprocess
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field

from deploy import provision, rc1_paper_state, shadow_host
from stocker_batch.disputes import REVIEW_LOCK
from stocker_batch.execution import SIMULATOR_SQL
from stocker_batch.postgres import ACCOUNT_LOCK


# All SQL names, paths and load order come from this release. Each tuple starts
# with the stable sort key's width, followed by the columns in COPY order.
_COMMON = {
    "close_runs": (1, "request_id target_session frozen_input result"),
    "alpaca_rejected_captures": (1, "selection_id request_id frozen_input"),
    "plan_disputes": (1, "sequence target_session plan_request_id conflict_request_id recorded_at "
                         "reviewed_at incoming decision evidence"),
    "open_intents": (1, "client_order_id plan_request_id security_id shares result notional kind previous_order_id"),
    "open_preflight": (2, "target_session plan_request_id result"),
    "paper_account": (1, "singleton account_id"),
}
_SHADOW = {
    "sentinel_checkpoints": (1, "session checkpoint_id previous_id payload"),
    "figi_inventory": (1, "session policy listings"),
    "figi_answers": (2, "observed asset_id decision"),
    "rc1_rehearsal": (1, "session account review request_id plan_digest quotes leader_marks "
                         "leader_confirmation input_digest"),
    "rc1_publication": (1, "session capture account seed request_id plan_digest"),
    "rc1_panel": (1, "singleton session initial evidence digest payload"),
}
_SIM = {
    "positions": (1, "security_id shares"),
    "closing_equity": (1, "plan_request_id session equity"),
    "opening_actions": (1, "plan_request_id session events evidence"),
    "action_ids": (1, "action_id plan_request_id"),
    "claims": (1, "action_id security_id amount payable activity_id ordinary_dividend"),
    "opening_lots": (3, "plan_request_id security_id slot shares"),
    "cash": (1, "account balance"),
    "quotes": (1, "security_id price"),
    "fills": (1, "client_order_id security_id shares price notional proceeds"),
    "rejections": (1, "client_order_id security_id shares notional reason"),
    "order_ids": (1, "client_order_id"),
}
_PAPER = {
    "paper_plan_approvals": (1, "approval_id plan_request_id account_id target_session nonce "
                                "rc1_verified_at rc1_review rc1_cash_digest"),
    "paper_submission_claims": (1, "client_order_id approval_id owner"),
}
TABLES = {
    "planning": {f"stocker_rebuild.{k}": v for k, v in (_COMMON | _SHADOW).items()}
                | {f"stocker_sim.{k}": v for k, v in _SIM.items()},
    "paper": {f"stocker_rebuild.{k}": v for k, v in (_COMMON | _PAPER).items()},
}
SEQUENCE = "stocker_rebuild.plan_disputes_sequence_seq"


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Table(_Record):
    rows: Annotated[int, Field(ge=0)]
    sha256: Annotated[str, Field(pattern="^[0-9a-f]{64}$")]


class Journal(_Record):
    last_value: Annotated[int, Field(ge=1, lt=2**63)]
    is_called: bool
    tables: dict[str, Table]


class Snapshot(_Record):
    version: Literal["rc1-pg16-v1", "rc1-pg16-v2"]
    account: str
    session: str | None
    journals: dict[str, Journal]
    paper_account: str | None = Field(default=None, exclude_if=lambda value: value is None)


class SnapshotBusy(ValueError):
    """An active local writer prevented a consistent snapshot."""


def _require(ok):
    if not ok:
        raise ValueError("RC1 database snapshot check failed")


def _schema(db, name):
    if name == "paper":
        _require(not db.execute(f"SELECT {SIMULATOR_SQL}").fetchone()[0])
    rows = db.execute("""
        SELECT n.nspname || '.' || c.relname, c.relkind::text, array_agg(a.attname::text), c.relrowsecurity
          FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
          LEFT JOIN pg_catalog.pg_attribute a
            ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
         WHERE n.nspname IN ('stocker_rebuild', 'stocker_sim') AND c.relkind NOT IN ('i', 'I')
         GROUP BY c.oid, n.nspname, c.relname, c.relkind, c.relrowsecurity
    """).fetchall()
    _require({key for key, *_ in rows} == TABLES[name].keys() | {SEQUENCE})
    for key, kind, columns, secured in rows:
        if key == SEQUENCE:
            _require(kind == "S")
        else:
            expected = set(TABLES[name][key][1].split())
            _require(kind == "r" and not secured)
            if key == "stocker_rebuild.paper_plan_approvals" and set(columns) != expected:
                # Older layouts qualify only for an unused v1 journal.
                prior = expected - {"rc1_cash_digest"}
                _require(set(columns) in (prior, prior - {"rc1_verified_at", "rc1_review"}))
                _require(db.execute("SELECT 1 FROM stocker_rebuild.paper_account").fetchone() is None)
            else:
                _require(set(columns) == expected)


def _identity(db, account):
    _require(not db.execute("""
        SELECT EXISTS (SELECT FROM stocker_rebuild.paper_account)
            OR EXISTS (SELECT FROM stocker_rebuild.open_intents WHERE kind IN ('paper_entry', 'paper_exit'))
            OR EXISTS (SELECT FROM stocker_rebuild.rc1_publication WHERE account <> %s)
            OR EXISTS (SELECT FROM stocker_rebuild.rc1_rehearsal WHERE account <> %s)
    """, (UUID(account), UUID(account))).fetchone()[0])
    day, = db.execute("SELECT max(session) FROM stocker_rebuild.rc1_publication").fetchone()
    return day.isoformat() if day else None


def _table(db, key, spec, output=None, check_space=None):
    width, fields = spec
    order = ",".join(str(i + 1) for i in range(width))
    projection = ",".join(fields.split())
    statement = f"COPY (SELECT {projection} FROM {key} ORDER BY {order}) TO STDOUT (FORMAT BINARY)"
    digest = sha256()
    remaining = 0
    with db.cursor() as cursor:
        with cursor.copy(statement) as stream:
            for data in stream:
                digest.update(data)
                if output is not None:
                    if check_space is not None and len(data) > remaining:
                        remaining = max(len(data), 8 * 1024**2)
                        check_space(remaining)
                    output.write(data)
                    remaining -= len(data)
        return Table(rows=cursor.rowcount, sha256=digest.hexdigest())


def _disputes(db, next_sequence):
    # Stream the review fields so Python applies the same Unicode whitespace
    # check as review-plan. Keep potentially large incoming snapshots in SQL.
    with db.cursor(name="rc1_disputes") as rows:
        rows.execute("""
            SELECT d.plan_request_id, d.conflict_request_id, d.reviewed_at IS NOT NULL,
                   d.decision, d.evidence,
                   d.sequence > 0 AND d.sequence < %s
                   AND isfinite(d.recorded_at) AND isfinite(d.target_session)
                   AND p.target_session = d.target_session
                   AND jsonb_typeof(d.incoming) = 'object'
                   AND (d.reviewed_at IS NULL OR isfinite(d.reviewed_at))
              FROM stocker_rebuild.plan_disputes d
              LEFT JOIN stocker_rebuild.close_runs p ON p.request_id = d.plan_request_id
        """, (next_sequence,))
        for plan, conflict, reviewed, decision, evidence, valid in rows:
            _require(valid and plan and plan.strip() and conflict and conflict.strip() and plan != conflict)
            if reviewed:
                _require(decision in ("confirm-original", "retire") and evidence and evidence.strip())
            else:
                _require(decision is None and evidence is None)


def _journal(db, name, folder=None, *, check_space=None, paper_account=None, planning=None):
    # Only the installed identity definition can be recreated from last_value and is_called.
    maximum = 2**63 - 1
    _require(db.execute(f"""
        SELECT seqtypid = 'bigint'::regtype, seqstart, seqincrement, seqmin, seqmax, seqcache, seqcycle
        FROM pg_catalog.pg_sequence WHERE seqrelid = '{SEQUENCE}'::regclass
    """).fetchone() == (True, 1, 1, 1, maximum, 1, False))
    last, called = db.execute(f"SELECT last_value, is_called FROM {SEQUENCE}").fetchone()
    _require(last + int(called) <= maximum)
    if name == "paper" and paper_account is None:
        _require((last, called) == (1, False))
        for key in TABLES[name]:
            _require(db.execute(f"SELECT 1 FROM {key} LIMIT 1").fetchone() is None)
    else:
        _disputes(db, last + int(called))
        if name == "paper":
            rc1_paper_state.verify(db, UUID(paper_account), planning)
    tables = {}
    for key, spec in TABLES[name].items():
        if key == "stocker_rebuild.paper_plan_approvals" and paper_account is None:
            spec = (1, "*")  # Empty COPY is identical across the three v1 layouts.
        if folder is None:
            tables[key] = _table(db, key, spec)
        else:
            with (folder / f"{name}.{key}.bin").open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                tables[key] = _table(db, key, spec, output, check_space)
                output.flush()
                os.fsync(output.fileno())
    return Journal(last_value=last, is_called=called, tables=tables)


@contextmanager
def _local(state, name, *, reading):
    _require(not any(os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS")))
    user = {"planning": "rc1_shadow", "paper": "rc1_paper"}[name]
    socket = str(state / "socket")
    shadow_host.private(state / "socket", stat.S_IFDIR | 0o700)
    with psycopg.connect(host=socket, dbname=name, user=user, autocommit=True, connect_timeout=5) as db:
        _require(160000 <= db.info.server_version < 170000 and db.info.host == socket)
        lock = "pg_try_advisory_lock_shared" if reading else "pg_try_advisory_lock"
        _require(db.execute("""
            SELECT current_database(), current_user, current_setting('listen_addresses'),
                   inet_server_addr() IS NULL
        """).fetchone() == (name, user, "", True))
        # Disputes can commit independently of account operations. Acquire both
        # session locks before taking the snapshot, including for the sequence.
        for key in (ACCOUNT_LOCK, REVIEW_LOCK):
            if not db.execute(f"SELECT {lock}(%s, %s)", key).fetchone()[0]:
                raise SnapshotBusy("RC1 database journal busy")
        with db.transaction():
            if reading:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET LOCAL lock_timeout='5s'")
            _schema(db, name)
            yield db


def export(binaries: Path, state: Path, destination: Path, *, check_space=None, include_paper=False) -> dict:
    """Read only the private journals. The host caller checks the release and cluster pin."""
    _require(binaries.is_absolute() and destination.is_absolute() and destination.resolve() == destination)
    result = _snapshot(state, destination, check_space, include_paper)
    return result.model_dump(mode="json")


def fingerprint(state: Path, *, include_paper=False) -> Snapshot:
    """Hash the same binary COPY streams without writing another export."""
    return _snapshot(state, None, None, include_paper)


def _snapshot(state, destination, check_space, include_paper):
    account = shadow_host.settings(state / "shadow.env")["STOCKER_RC1_SHADOW_ACCOUNT"]
    _require(UUID(account).int and str(UUID(account)) == account)
    if destination is not None:
        destination.mkdir(mode=0o700)
    with _local(state, "planning", reading=True) as planning:
        with _local(state, "paper", reading=True) as paper:
            session = _identity(planning, account)
            bound = paper.execute("SELECT account_id FROM stocker_rebuild.paper_account").fetchone()
            paper_account = str(bound[0]) if bound else None
            _require(not bound or (include_paper and bound[0].int and paper_account != account))
            journals = {"paper": _journal(paper, "paper", destination, check_space=check_space,
                                          paper_account=paper_account, planning=planning)}
        journals["planning"] = _journal(planning, "planning", destination, check_space=check_space)
    return Snapshot(version="rc1-pg16-v2" if bound else "rc1-pg16-v1", account=account,
                    session=session, journals=journals, paper_account=paper_account)


@contextmanager
def _binary(path):
    shadow_host.private(path, stat.S_IFREG | 0o600)
    info = path.lstat()
    _require(info.st_nlink == 1)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        _require(os.path.samestat(info, os.fstat(stream.fileno())))
        yield stream


def validate_header(snapshot: Snapshot) -> None:
    """Check the journal identities and declared inventory without reading the exports."""
    _require(str(UUID(snapshot.account)) == snapshot.account and UUID(snapshot.account).int)
    _require(snapshot.session is None or date.fromisoformat(snapshot.session).isoformat() == snapshot.session)
    _require(snapshot.journals.keys() == TABLES.keys())
    active = snapshot.version == "rc1-pg16-v2"
    if active:
        account = snapshot.paper_account
        _require(account and UUID(account).int and str(UUID(account)) == account
                 and account != snapshot.account and snapshot.session)
    else:
        _require(snapshot.paper_account is None)
    for name, tables in TABLES.items():
        journal = snapshot.journals[name]
        _require(journal.tables.keys() == tables.keys())
        if name == "paper" and active:
            rows = {key: journal.tables[f"stocker_rebuild.{key}"].rows for key in _COMMON | _PAPER}
            _require(rows["paper_account"] == 1 and rows["alpaca_rejected_captures"] == 0
                     and rows["close_runs"] == rows["paper_plan_approvals"] > 0
                     and rows["open_preflight"] <= rows["close_runs"]
                     and rows["paper_submission_claims"] <= rows["open_intents"])
        elif name == "paper":
            _require((journal.last_value, journal.is_called) == (1, False))
        for key in tables:
            item = journal.tables[key]
            _require(not item.rows or (active if name == "paper" else key != "stocker_rebuild.paper_account"))


def validate(source: Path, metadata: dict) -> None:
    """Check the complete inventory and bytes without running any database process."""
    snapshot = Snapshot.model_validate(metadata)
    validate_header(snapshot)
    shadow_host.private(source, stat.S_IFDIR | 0o700)
    expected = {f"{name}.{key}.bin" for name in TABLES for key in TABLES[name]}
    _require({p.name for p in source.iterdir()} == expected)
    for name, journal in snapshot.journals.items():
        for key, item in journal.tables.items():
            path = source / f"{name}.{key}.bin"
            with _binary(path) as stream:
                _require(file_digest(stream, "sha256").hexdigest() == item.sha256)


def _load(db, source, name, snapshot, *, planning=None):
    _require(all(t.rows == 0 for t in _journal(db, name).tables.values()))
    saved = snapshot.journals[name]
    for key, (_, fields) in TABLES[name].items():
        sql = f"COPY {key} ({','.join(fields.split())}) FROM STDIN (FORMAT BINARY)"
        digest = sha256()
        with _binary(source / f"{name}.{key}.bin") as stream, db.cursor() as cursor:
            with cursor.copy(sql) as copy:
                while data := stream.read(1024 * 1024):
                    digest.update(data)
                    copy.write(data)
        _require(digest.hexdigest() == saved.tables[key].sha256)
    db.execute(f"SELECT setval('{SEQUENCE}', %s, %s)", (saved.last_value, saved.is_called))
    _require(_journal(db, name, paper_account=snapshot.paper_account, planning=planning) == saved)
    if name == "planning":
        _require(_identity(db, snapshot.account) == snapshot.session)


@contextmanager
def _temporary(binaries, root):
    options = dict(check=True, capture_output=True, env=dict(PATH="/usr/bin:/bin", HOME=str(root), LC_ALL="C"))
    pg = [binaries / "pg_ctl", "-D", root / "data", "-w"]
    subprocess.run([*pg, "-l", root / "postgres.log", "start"], **options)
    try:
        yield
    finally:
        subprocess.run([*pg, "-m", "fast", "stop"], **options)


def restore(binaries: Path, source: Path, metadata: dict, destination: Path, *, finalize=None) -> None:
    """Only create a new, separately provisioned and stopped host."""
    validate(source, metadata)
    snapshot = Snapshot.model_validate(metadata)
    _require(not os.path.lexists(destination) and not destination.resolve().is_relative_to(source))
    provision.provision(binaries, destination, initialized=False)
    marker = destination / "initialized"
    with _temporary(binaries, destination):
        with _local(destination, "planning", reading=False) as db:
            _load(db, source, "planning", snapshot)
        with _local(destination, "planning", reading=True) as planning:
            with _local(destination, "paper", reading=False) as db:
                _load(db, source, "paper", snapshot, planning=planning)
                if snapshot.paper_account:
                    db.execute("ALTER DATABASE paper SET default_transaction_read_only = on")
                    db.execute("REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES "
                               "IN SCHEMA stocker_rebuild FROM rc1_paper")
        if snapshot.paper_account:
            with _local(destination, "paper", reading=True) as db:
                _require(db.execute("SHOW default_transaction_read_only").fetchone() == ("on",))
                _require(not db.execute("""
                    SELECT bool_or(has_table_privilege(oid, 'INSERT,UPDATE,DELETE,TRUNCATE'))
                    FROM pg_class WHERE relnamespace='stocker_rebuild'::regnamespace AND relkind='r'
                """).fetchone()[0])
    shadow = destination / "shadow.env"
    generated = shadow_host.settings(shadow)["STOCKER_RC1_SHADOW_ACCOUNT"]
    with shadow.open("r+") as config:
        text = config.read().replace(generated, snapshot.account)
        config.seek(0)
        config.write(text)
        config.truncate()
        config.flush()
        os.fsync(config.fileno())
    _require(shadow_host.settings(shadow)["STOCKER_RC1_SHADOW_ACCOUNT"] == snapshot.account)
    if finalize is not None:
        finalize()
    marker.touch(mode=0o600, exist_ok=False)
