"""One locked daily research pass. No brokerage operations or trade authorization."""

from datetime import date, datetime, timezone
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

from deploy import aegis_context, aegis_max, release_digest, testudo_host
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


def _retain(folder, name, data):
    """A second, write-once evidentiary copy outside replaceable state."""
    for directory in (RECOVERY, RECOVERY / folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        s = directory.lstat()
        require(directory.resolve(strict=True) == directory and s.st_uid == os.getuid() and s.st_mode == 0o40700)
    ledger.write(directory / name, data)


def _supplement(root, observation, acquire):
    day = observation.receipt.session
    path = root / "context" / f"{day}.json"
    if not os.path.lexists(path):
        _guard()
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


def process(db, root, *, due, seed, prior_actions, anchor, snapshot, acquire, check_only):
    """Keep the latest native supplement even when an earlier close requires review."""
    require(db.read_only is True and db.autocommit and due >= FIRST)
    require(db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    receipts = testudo_ingest.sessions(db)
    if due > FIRST and not check_only and due in receipts:
        current = _observation(db, due, receipts[due])
        _supplement(root, current, acquire)
    controller, reading = aegis_max.checked(snapshot)
    observations = dict(db.execute("SELECT session, digest FROM testudo_evidence.days")) if receipts else {}
    tip = ledger.restore(root, seed, anchor, controller, reading, receipts, observations, not check_only)
    require(tip.reading.session <= due)
    if tip.reading.session != FIRST:
        old = _observation(db, tip.reading.session, receipts[tip.reading.session])
        row = json.loads(ledger.read(root / "history" / f"{tip.reading.session}.json"),
                         object_pairs_hook=unique_keys)
        require(row["observation"] == old.digest)
        prior_actions = old.actions
    if not check_only:
        if root == WORK and tip.reading.session > FIRST:
            _archive(root, tip)
        while tip.reading.session < due:
            day = tip.reading.next_open
            require(day <= due and day in receipts)
            obs = _observation(db, day, receipts[day])
            payload = _supplement(root, obs, acquire)
            _guard()
            tip = ledger.append(root, tip, controller, obs, prior_actions, payload, aegis_context.decode)
            if root == WORK:
                _archive(root, tip)
            prior_actions = obs.actions
    require(tip.reading.session == due)
    return tip


def run(action, now):
    require(action in ("close", "check") and now.utcoffset() is not None)
    os.umask(0o077)
    seed, earlier, anchor = _installed()
    with testudo_host._locked(WORK):
        due = testudo_host._due(now)
        with _reader() as db:
            db.read_only = True
            tip = process(db, WORK, due=due, seed=seed, prior_actions=earlier, anchor=anchor,
                          snapshot=SNAPSHOT, acquire=aegis_context.acquire, check_only=action == "check")
        _guard()
        status = dict(profile=ledger.VERSION, session=str(tip.reading.session), next_open=str(tip.reading.next_open),
                      lineage=tip.lineage, voters=tip.reading.voters, trading_enabled=False,
                      target=tip.reading.target, days=len(list((WORK / "history").glob("*.json"))))
        if action == "close":
            ledger.write(WORK / "status.json", ledger.encode(status), cache=True)
            (WORK / "ATTENTION").unlink(missing_ok=True)
        return dict(status, input_warnings=tip.state.get("input_warnings", {}))


def main(action):
    now = datetime.now(timezone.utc)
    try:
        result = run(action, now)
    except Exception as error:
        stages = {"_observation", "_installed", "_guard", "_reader", "_supplement", "_archive",
                  "restore", "append", "decode", "acquire", "roll", "advance", "ranked", "process", "_retain"}
        stage = "run"
        tb = error.__traceback__
        while tb:
            if tb.tb_frame.f_code.co_name in stages:
                stage = tb.tb_frame.f_code.co_name
            tb = tb.tb_next
        print("AEGIS_DAILY_REVIEW_REQUIRED", stage)
        if action == "close" and WORK.is_dir() and WORK.resolve() == WORK:
            ledger.write(WORK / "ATTENTION", b"AEGIS_DAILY_REVIEW_REQUIRED\n", cache=True)
            folder = WORK / "reviews"
            if folder.is_dir() and folder.resolve() == folder:
                day = testudo_host._due(now)
                path = folder / f"{day}.json"
                if not os.path.lexists(path):
                    status = dict(due=str(day), stage=stage, attempted_at=now.isoformat(), failure=type(error).__name__,
                                  supplement=(WORK / "context" / path.name).is_file())
                    ledger.write(path, ledger.encode(status))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) == 2 else ""))
