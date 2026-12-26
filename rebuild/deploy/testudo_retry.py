"""Bounded, market-data-only repair for the separate Testudo collector."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

import psycopg

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import shadow_host, testudo_archive as archive, testudo_host as host, testudo_ops as ops
from deploy import testudo_service as service
from deploy.rc1_files import DIRECTORY, require
from stocker_batch import rc1_daily, testudo_ingest, testudo_repair, testudo_roll
from stocker_batch.alpaca_paper import PAPER_BINDINGS


def _origin(work, identity, seed, due, captures, journal):
    require(not os.path.lexists(work / service._PENDING))
    rows = service._load(work, identity["origin"])
    service._known(work, rows)
    require(rows and seed <= rows[-1].close <= rows[-1].due <= due)
    last = rows[-1]
    folder = ops._generation(work / "vault", last.due, last.pin)
    manifest = service._manifest(folder, last)
    require(ops.INDEX in manifest.files)
    sealed = ops.evidence(folder, manifest)
    if last.close == due:
        if due != seed:
            require(last.captured and host._receipt(captures, due) == sealed[f"daily/{due}.json"])
        return due, sealed
    with psycopg.connect(journal, autocommit=True, passfile=os.devnull, connect_timeout=5) as db:
        db.read_only = True
        saved = testudo_roll.read(db, compact=True, **identity)
        days = testudo_ingest.sessions(db)
        close = saved.tip.state.signals.session
        require(last.close <= close <= due and host._committed(saved, seed, captures, retained=days) is None)
    if "recovery.json" in manifest.files:
        previous = archive._previous((folder, last.pin), archive._recovery(work))
        require(not previous or previous.keys() <= {str(day) for day in days})
    boundary = f"daily/{close}.json"
    if close != seed and boundary in sealed:
        require(host._receipt(captures, close) == sealed[boundary])
    retained = sealed.copy()
    for day, digest in days.items():
        name = f"daily/{day}.json"
        require(re.fullmatch("[0-9a-f]{64}", digest) and sealed.get(name, digest) == digest)
        retained[name] = digest
    return close, retained


def run(clock):
    require(not set(os.environ).intersection(PAPER_BINDINGS) and not any(k.startswith("PG") for k in os.environ))
    cfg, state, work, collector, journal, identity, seed = host._environment()
    captures = state / "captures"
    shadow_host.private(captures, DIRECTORY)

    def authorize():
        require(host._disabled(state) == cfg)
        settings = shadow_host.settings(state / "market.env")
        require(settings.keys() == shadow_host.BINDINGS)
        for name in PAPER_BINDINGS[:2]:
            os.environ[name] = settings[name]

    with host._locked(work), ops._lock(work, write=False):
        require(host._disabled(state) == cfg and host._json(work / "identity.json") == dict(identity, seed=str(seed)))
        calendar, due = rc1_daily.completed_session(clock())
        require(calendar.is_session(seed))
        close, retained = _origin(work, identity, seed, due, captures, journal)
        if close == due:
            return dict(status="complete", through=str(due), recovered=[])
        try:
            with psycopg.connect(collector, autocommit=True, passfile=os.devnull, connect_timeout=5) as db:
                db.read_only = True
                return testudo_repair.repair(db, captures, close=close, retained=retained,
                                             authorize=authorize, clock=clock)
        finally:
            for name in PAPER_BINDINGS[:2]:
                os.environ.pop(name, None)


def main():
    os.umask(0o077)
    try:
        require(len(sys.argv) == 1)
        result = run(lambda: datetime.now(timezone.utc))
    except Exception:
        result = dict(status="blocked", reason="TESTUDO_REPAIR_FAILED")
    print(json.dumps(result))
    return int(result["status"] != "complete")


if __name__ == "__main__":
    raise SystemExit(main())
