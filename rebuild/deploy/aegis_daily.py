"""One locked daily research pass. No brokerage operations or trade authorization."""

from contextlib import contextmanager
from datetime import date, datetime, timezone
import fcntl
from functools import partial
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys

import psycopg

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import aegis_context, aegis_incident, aegis_max, aegis_ownership, release_digest, testudo_host
from stocker_batch import aegis_journal as ledger, rc1_actions, testudo_ingest
from stocker_batch.aegis_books import require
from stocker_batch.alpaca_data import action_window
from stocker_batch.json_fields import unique_keys

BASE = Path("/home/stocker-testudo/testudo")
RESEARCH = BASE / "research"
WORK = RESEARCH / "max-state"
SNAPSHOT = (RESEARCH / "aegis-max-a18f1188849d38c0cc777d59ba66da945da53990"
            / "Testudo-v7-reviewed-20261224.zip")
RUNTIME = BASE / "release-0a1c5525d/.venv/bin/python"
DSN = "postgresql://rc1_shadow@/testudo_shadow?host=/home/stocker-testudo/testudo/state/socket"
FIRST = date(2026, 12, 24)
RECOVERY = BASE / "max-evidence"


class AwaitingClose(ValueError):
    """Only the newest due close is missing. An older gap requires review."""


def _guard():
    require(not any(k.startswith(("PG", "APCA_", "STOCKER_")) for k in os.environ))
    require(sys.flags.isolated and sys.flags.dont_write_bytecode and Path(sys.executable) == RUNTIME
            and os.getuid() == os.geteuid() == 1002 and pwd.getpwuid(1002).pw_name == "stocker-testudo")
    for path in (WORK, WORK / "history", WORK / "context", WORK / "reviews"):
        s = path.lstat()
        require(path.resolve() == path and s.st_uid == 1002 and s.st_mode == 0o40700)
    require(testudo_host._disabled(BASE / "state")["certified_for_trading"] is False)


def _installed():
    _guard()
    root = Path(__file__).resolve().parents[2]
    pins = json.loads(ledger.read(WORK / "identity.json"), object_pairs_hook=unique_keys)
    rev = pins["revision"]
    require(re.fullmatch("[0-9a-f]{40}", rev) and root == RESEARCH / ("max-" + rev)
            and ledger.read(root / "REVISION").decode().strip() == rev
            and ledger.read(root / "APP_SHA256").decode().strip() == pins["app"]
            and release_digest.application(root) == pins["app"])
    seed = ledger.read(root / "seed.json.gz")
    actions = ledger.read(root / "initial-actions.json")
    require(ledger.digest(seed) == pins["seed"] and ledger.digest(actions) == pins["actions"])
    baseline = json.loads(actions, object_hook=rc1_actions._decode)
    require(baseline["session"] == str(FIRST))
    earlier = rc1_actions.Capture(*action_window(FIRST, FIRST), baseline["groups"])
    anchor = ledger.digest(ledger.encode([ledger.VERSION, aegis_max.FROZEN, pins["seed"], pins["actions"]]))
    return seed, earlier, anchor


def _observation(db, day, receipt):
    obs = testudo_ingest.lookup(db, day)
    require(obs is not None and obs.receipt.version == "rc1-daily-1"
            and obs.receipt.session == day and obs.receipt_sha256 == receipt)
    return obs


def _reader():
    folder = BASE / "state/socket"
    require(folder.resolve(strict=True) == folder and folder.lstat().st_uid == 1002
            and folder.lstat().st_mode == 0o40700)
    endpoint = (folder / ".s.PGSQL.5432").lstat()
    require(endpoint.st_uid == 1002 and stat.S_ISSOCK(endpoint.st_mode))
    return psycopg.connect(DSN, autocommit=True, connect_timeout=8, passfile=os.devnull,
                           options="-c default_transaction_read_only=on -c statement_timeout=60000")


def _retained(folder, *, create=False):
    for directory in (RECOVERY, RECOVERY / folder):
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        s = directory.lstat()
        require(directory.resolve(strict=True) == directory and s.st_uid == os.getuid() and s.st_mode == 0o40700)
    return directory


def _retain(folder, name, data):
    """A second, write-once evidentiary copy outside replaceable state."""
    ledger.write(_retained(folder, create=True) / name, data)


def _supplement(root, observation, acquire):
    day = observation.receipt.session
    path = root / "context" / f"{day}.json"
    if not os.path.lexists(path):
        _guard()
        history = root / "history" / path.name
        if root == WORK and os.path.lexists(RECOVERY / "context" / path.name):
            payload = ledger.read(_retained("context") / path.name)
            aegis_context.decode(payload, day, observation)
            if os.path.lexists(history):
                row = json.loads(ledger.read(history), object_pairs_hook=unique_keys)
                require(row["supplement"] == ledger.digest(payload))
        else:
            require(not os.path.lexists(history)
                    and (root != WORK or not os.path.lexists(RECOVERY / "history" / path.name)))
            payload = acquire(BASE / "state", day, observation)
        _guard()
        ledger.write(path, payload)
    payload = ledger.read(path)
    if root == WORK:
        _retain("context", path.name, payload)
    return payload


def _archive(root, tip):
    """The digest binds all earlier dates. Never overwrite a conflict."""
    name = f"{tip.reading.session}.json"
    row = ledger.read(root / "history" / name)
    context = ledger.read(root / "context" / name)
    require(ledger.digest(row) == tip.lineage and json.loads(row)["supplement"] == ledger.digest(context))
    _retain("context", name, context)
    _retain("history", name, row)


def _restore_contexts(db, due, receipts, observations):
    """Restore only already-published supplements. Never acquire a replacement for missing evidence."""
    present = {p.name for p in (WORK / "context").glob("*.json")}
    for path in sorted((WORK / "history").glob("*.json")):
        if path.name in present:
            continue
        day = date.fromisoformat(path.stem)
        require(path.name == f"{day}.json" and FIRST < day <= due and day in receipts)
        raw = ledger.read(path)
        row = json.loads(raw, object_pairs_hook=unique_keys)
        obs = _observation(db, day, receipts[day])
        require(row["session"] == str(day) and row["version"] == ledger.VERSION
                and row["receipt"] == obs.receipt_sha256 and row["observation"] == observations[day] == obs.digest)
        if os.path.lexists(RECOVERY / "history" / path.name):
            require(ledger.read(_retained("history") / path.name) == raw)
        # _supplement validates the retained bytes against this observation and
        # history digest before writing. Full chain and checkpoint checks follow.
        _supplement(WORK, obs, None)


def process(db, root, *, due, seed, prior_actions, anchor, snapshot, acquire, check_only, rebuilt=None):
    """Keep the latest native supplement even when an earlier close requires review."""
    require(db.read_only is True and db.autocommit and due >= FIRST)
    require(db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    receipts = testudo_ingest.sessions(db)
    controller, reading = aegis_max.checked(snapshot)
    observations = dict(db.execute("SELECT session, digest FROM testudo_evidence.days")) if receipts else {}
    if root == WORK and not check_only:
        _restore_contexts(db, due, receipts, observations)
    require(rebuilt is None or (check_only is True and root != WORK and acquire is None))
    restart = {} if rebuilt is None else {"rebuilt": rebuilt}
    tip = ledger.restore(root, seed, anchor, controller, reading, receipts, observations, not check_only, **restart)
    require(tip.reading.session <= due)
    if tip.reading.session != FIRST:
        old = _observation(
            db, tip.reading.session, receipts[tip.reading.session])
        row = json.loads(ledger.read(root / "history" / f"{tip.reading.session}.json"),
                         object_pairs_hook=unique_keys)
        require(row["observation"] == old.digest)
        prior_actions = old.actions
    if not check_only:
        if root == WORK and tip.reading.session > FIRST:
            _archive(root, tip)
        if due in receipts and tip.reading.next_open < due:
            # The current vendor window may expire before an older gap is resolved.
            # This evidence has no standing until screened against the true predecessor.
            provisional = root / "reviews" / f"capture-{due}.json"
            if not os.path.lexists(provisional) and not os.path.lexists(root / "context" / f"{due}.json"):
                captured = acquire(BASE / "state", due, _observation(db, due, receipts[due]), tip.state)
                _guard()
                ledger.write(provisional, captured)
        while tip.reading.session < due:
            day = tip.reading.next_open
            if day == due and day not in receipts:
                raise AwaitingClose("Awaiting latest market close")
            require(day <= due and day in receipts)
            obs = _observation(db, day, receipts[day])
            require(obs.digest == observations[day])

            def acquire_current(directory, session, record):
                provisional = root / "reviews" / f"capture-{session}.json"
                if os.path.lexists(provisional):
                    candidate = ledger.read(provisional)
                    try:
                        _screen(db, tip.state, prior_actions, record, candidate)
                    except (ValueError, ArithmeticError, TypeError, KeyError):
                        pass  # Preserve the rejected capture and attempt a fresh acquisition.
                    else:
                        return candidate
                return acquire(directory, session, record, tip.state)

            payload = _supplement(root, obs, acquire_current)
            _guard()
            tip = ledger.append(root, tip, controller, obs, prior_actions, payload, aegis_context.decode,
                                unheld=partial(aegis_ownership.proof, snapshot, root, tip.state, lineage=tip.lineage))
            if root == WORK:
                _archive(root, tip)
            prior_actions = obs.actions
    require(tip.reading.session == due)
    return tip


def _inventory(*, allow_missing=False):
    """Only lookup-only recovery can inspect a valid primary after losing a second copy."""
    names = {p.name for p in (WORK / "history").glob("*.json")}
    for folder in ("context", "history"):
        active = WORK / folder
        require({p.name for p in active.glob("*.json")} == names)
        if (names and not allow_missing) or os.path.lexists(RECOVERY / folder):
            retained = _retained(folder)
            saved = {p.name for p in retained.glob("*.json")}
            require(saved <= names if allow_missing else saved == names)
            for name in saved:
                require(ledger.read(active / name) == ledger.read(retained / name))
    return len(names)


@contextmanager
def _exclusive():
    """Both commands use the existing writer inode, including on a read-only inspection."""
    path = WORK / ".writer.lock"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
        info = os.fstat(lock.fileno())
        require(info.st_mode == 0o100600 and info.st_nlink == 1 and info.st_uid == os.getuid())
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(info, path.lstat()))
        yield


def _screen(db, state, earlier, record, payload, *, decoded=None):
    """Do not seal an incomplete supplement while same-session retries are possible."""
    day = record.receipt.session
    prior = aegis_context.closing_calendar(day).previous_session(day).date()
    if state["session"] != str(prior):
        # Preserve the current capture across a gap. No decision can cross it.
        return
    previous = earlier if prior == FIRST else _observation(db, prior, testudo_ingest.sessions(db)[prior]).actions
    try:
        # Reuse only the result for these exact bytes in the current capture.
        # The subsequent journal transition verifies the retained bytes independently.
        if decoded is None:
            decoded = aegis_context.decode(payload, day, record)
        prices, yields, terms = decoded
        ledger.market_context(state, day, prices, yields)
        ledger.aegis_amendments.screen(state, record, previous, terms,
                                       unheld=partial(aegis_ownership.proof, SNAPSHOT, WORK, state))
    except (ValueError, ArithmeticError, TypeError, KeyError):
        _guard()
        ledger.write(WORK / "reviews" / f"{day}-{ledger.digest(payload)}.json", payload)
        raise


def _active(action, now):
    seed, earlier, anchor = _installed()
    due = testudo_host._due(now)

    def acquire(directory, day, record, state):
        ids = {lot.security_id for p in state["books"].values() for lot in ledger.books.lots(p.book)}
        ids.update(state["prices"])
        tracked = {x["ticker"]: x.get("cusip") for x in state["assets"].values() if x["sid"] in ids}

        def screen(payload, decoded):
            _screen(db, state, earlier, record, payload, decoded=decoded)

        return aegis_context.acquire(directory, day, record, tracked=tracked, screen=screen)

    with _reader() as db:
        db.read_only = True
        tip = process(db, WORK, due=due, seed=seed, prior_actions=earlier, anchor=anchor,
                      snapshot=SNAPSHOT, acquire=acquire, check_only=action == "check")
    _guard()
    status = dict(profile=ledger.VERSION, session=str(tip.reading.session), next_open=str(tip.reading.next_open),
                  lineage=tip.lineage, voters=tip.reading.voters, trading_enabled=False,
                  target=tip.reading.target, days=_inventory())
    if action == "close":
        ledger.write(WORK / "status.json", ledger.encode(status), cache=True)
        (WORK / "ATTENTION").unlink(missing_ok=True)
    else:
        require(not os.path.lexists(WORK / "ATTENTION")
                and ledger.read(WORK / "status.json") == ledger.encode(status))
    return dict(status, input_warnings=tip.state.get("input_warnings", {}))


def _stage(error):
    stages = {"_observation", "_installed", "_guard", "_reader", "_supplement", "_archive", "_inventory",
              "restore", "append", "decode", "acquire", "roll", "advance", "ranked", "process", "_retain"}
    stage = "run"
    tb = error.__traceback__
    while tb:
        if tb.tb_frame.f_code.co_name in stages:
            stage = tb.tb_frame.f_code.co_name
        tb = tb.tb_next
    return stage


def _review(now, error):
    ledger.write(WORK / "ATTENTION", b"AEGIS_DAILY_REVIEW_REQUIRED\n", cache=True)
    folder = WORK / "reviews"
    if folder.is_dir() and folder.resolve() == folder:
        day = testudo_host._due(now)
        path = folder / f"{day}.json"
        if not os.path.lexists(path):
            status = dict(due=str(day), stage=_stage(error), attempted_at=now.isoformat(), failure=type(error).__name__,
                          supplement=(WORK / "context" / path.name).is_file())
            ledger.write(path, ledger.encode(status))


def run(action, now):
    require(action in ("close", "check") and now.utcoffset() is not None)
    os.umask(0o077)
    _guard()
    with _exclusive():
        try:
            return _active(action, now)
        except Exception as error:
            if action == "close":
                try:
                    if not isinstance(error, (AwaitingClose, aegis_context.SourceUnavailable)):
                        revision = Path(__file__).resolve().parents[2].name.removeprefix("max-")
                        aegis_incident.record(BASE, "close", revision, dict(status="blocked", stage=_stage(error)))
                finally:
                    _review(now, error)
            raise


def main(action):
    now = datetime.now(timezone.utc)
    try:
        result = run(action, now)
    except BlockingIOError:
        print("AEGIS_DAILY_BUSY")
        return 1
    except Exception as error:
        print("AEGIS_DAILY_REVIEW_REQUIRED", _stage(error))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) == 2 else ""))
