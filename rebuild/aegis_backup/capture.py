"""Take a private local snapshot. No network, broker requests or changes to service state."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import signal

from aegis_backup import database
from aegis_display import paper_snapshot
from deploy import aegis_daily as daily, aegis_incident as incident, aegis_timer
from deploy import aegis_cold_seed as boundary, aegis_cold_switch as switch
from deploy import aegis_paper_host as host, aegis_paper_source as pins
from deploy import testudo_ops as ops, testudo_service as service
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys


BIN = daily.BASE / "release-0a1c5525d/runtime/pg16/bin"
BOUNDARY = {
    "seed.json.gz": (pins._ROOT / "seed.json.gz", boundary.SEED),
    "initial-actions.json": (pins._ROOT / "initial-actions.json", boundary.ACTIONS),
    "identifiers.json": (daily.BASE / "cold-inputs-v7/identifiers.json", boundary.IDENTIFIERS),
    "snapshot.zip": (daily.SNAPSHOT, daily.aegis_max.FROZEN),
}
DAY = r"\d{4}-\d{2}-\d{2}"
FORMAT = "aegis-invested/1"


def read_json(path):
    return json.loads(log.read(path), object_pairs_hook=unique_keys)


def _copy(source, target, expected=None):
    require(source.resolve(strict=True) == source)
    raw = log.read(source)
    require(expected is None or log.digest(raw) == expected)
    log.write(target, raw)


def _mirror(folder):
    count = daily._inventory()
    for name in ("identity.json", "status.json", "latest.gz", "pending.gz"):
        _copy(daily.WORK / name, folder / name)
    if count > 1 or incident.present(daily.WORK / "previous.gz"):
        _copy(daily.WORK / "previous.gz", folder / "previous.gz")
    for name in ("context", "history", "reviews"):
        out = folder / name
        out.mkdir(mode=0o700)
        source = (daily.WORK if name == "reviews" else daily.RECOVERY) / name
        for path in source.iterdir():
            pattern = rf"(?:capture-)?{DAY}(?:-[a-f0-9]{{64}})?" if name == "reviews" else DAY
            require(re.fullmatch(pattern + r"\.json", path.name))
            _copy(path, out / path.name)
        if name != "reviews":
            require(len(list(out.iterdir())) == count > 0)
    status = read_json(folder / "status.json")
    require(status["days"] == count and status["trading_enabled"] is False)
    return status["session"], status["lineage"]


def _stops():
    return dict(incident=incident.present(daily.BASE / incident.NAME),
                manual=incident.present(host.timer.WORK / "HOLD"),
                attention=incident.present(daily.WORK / "ATTENTION"))


def _evidence(folder, stops):
    folder.mkdir(mode=0o700)
    if stops["incident"]:
        _copy(daily.BASE / incident.NAME, folder / incident.NAME)
    # Retain the presence of arbitrary manual stops without copying operator text.
    for path in daily.BASE.iterdir():
        if re.fullmatch(r"max-consumed-[0-9a-f]{64}\.json", path.name):
            _copy(path, folder / path.name)
        elif re.fullmatch(r"max-incident-evidence-[0-9a-f]{12}", path.name):
            switch.private(path)
            dest = folder / path.name
            dest.mkdir(mode=0o700)
            for item in path.iterdir():
                if re.fullmatch(r"released-[A-Za-z0-9_-]+\.json", item.name):
                    _copy(item, dest / item.name)


def _market(work, folder):
    identity = read_json(work / "identity.json")["origin"]
    require(not incident.present(work / "testudo-pending"))
    latest = service._load(work, identity)[-1]
    source = ops._generation(work / "vault", latest.due, latest.pin)
    saved, index = ops._read(source, latest.pin)
    service._check(saved, latest)
    require(saved.captured)
    ops._copy(source, folder, latest.pin, index)
    return latest.model_dump(mode="json")


def _settings(pin):
    require(not incident.present(daily.BASE / "max-switch.pending"))
    settings = host._settings(switch.PAPER, pin, held=True)
    require(settings[0].recurring and read_json(host.timer.WORK / "mandate.json")["app"] == switch.PAPER_APP)
    require(host.shadow_host.inspect(daily.BASE / "release-0a1c5525d", host.STATE, host.COLLECTOR,
                                     expected_application=settings[4]["application_sha256"])
            == (settings[1], settings[5]))
    units = host.timer.units(switch.PAPER, pin, recurring=True) | aegis_timer.units(pins._REVISION)
    require(all(log.read(switch.UNITS / name) == raw for name, raw in units.items()))
    return settings


def _reserved(now):
    market = now.astimezone(paper_snapshot.paper_view.NY)
    return (paper_snapshot.reserved(now)
            or market.hour in (17, 19, 21, 23) and 2 <= market.minute < 17)


@contextmanager
def _archive_reader(work):
    switch.private(work)
    path = work / ".writer.lock"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
        info = os.fstat(lock.fileno())
        require(info.st_mode == 0o100600 and info.st_nlink == 1 and info.st_uid == os.getuid())
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        require(os.path.samestat(info, path.lstat()))
        with ops._lock(work, write=False):
            yield


@contextmanager
def guarded():
    """Skip contested or reserved windows. Bound time with the writer held."""
    def timeout(*_):
        raise TimeoutError("Backup snapshot exceeded the lock budget")

    daily._guard()
    require(not _reserved(datetime.now(timezone.utc)))
    previous = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(120)
    try:
        with ops._lock(daily.BASE, write=False), daily._exclusive():
            require(not incident.present(daily.BASE / "max-switch.pending"))
            yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def collect(folder: Path):
    switch.private(folder.parent)
    folder.mkdir(mode=0o700)
    work = daily.RESEARCH / "shadow-2016"
    with guarded(), _archive_reader(work):
        daily_release = pins._collector()
        require(daily_release._installed()[2] == pins._ANCHOR)
        raw = host._read(host.timer.WORK / "mandate.json")
        pin = log.digest(raw)
        settings = _settings(pin)
        stops = _stops()
        log.write(folder / "mandate.json", raw)
        for name, (path, digest) in BOUNDARY.items():
            _copy(path, folder / name, digest)
        close, lineage = _mirror(folder)
        _evidence(folder / "records", stops)
        market = _market(work, folder / "market")
        stamp = datetime.now(timezone.utc).isoformat()
        database.capture(folder / "database", settings, BIN)
        require(_settings(pin) == settings and _stops() == stops)
    manifest = dict(format=FORMAT, observed=stamp, close=close, lineage=lineage,
                    market=market, stops=stops, mandate=pin)
    log.write(folder / "backup.json", log.encode(manifest))
    return manifest
