"""Receipt selection, bounded shared inventories and generation-specific transfer."""

from datetime import date
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from aegis_backup import archive_store as store, capture, envelope
from deploy import rc1_files
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json


FORMAT = "aegis-shared/1"


def path(folder, digest):
    return folder / f"{store.pin(digest)}.verified.json"


def match(folder, digest, result):
    store._match(path(folder, digest), canonical_json(result))


def _read(folder, digest):
    receipt = path(folder, digest)
    envelope._regular(receipt, 1 << 20)
    result = capture.read_json(receipt)
    require(result["status"] == "verified" and result["trading_enabled"] is False
            and result["recovery_hold"] is True and str(date.fromisoformat(result["close"])) == result["close"])
    match(folder, digest, result)
    return result


def select(folder, shared, lineage, source=None, account=None):
    result = _read(folder, source if source is not None else shared)
    require(result["shared_sha256"] == store.pin(shared) and result["lineage"] == store.pin(lineage))
    if source is not None:
        require(result["source_sha256"] == source and result["account_sha256"] == store.pin(account))
    else:
        require(result.keys() == {"status", "close", "lineage", "shared_sha256", "trading_enabled",
                                  "recovery_hold", "books", "voters", "target"})
    return result


def manifest(root, shared, digest, lineage):
    store.role(shared, "shared")
    folder = root / "manifest"
    store.open_into(shared, digest, folder)
    require([p.name for p in folder.iterdir()] == ["shared.json"])
    saved = folder / "shared.json"
    envelope._regular(saved, 32 << 20)
    data = capture.read_json(saved)
    require(data.keys() == {"format", "close", "epoch", "lineage", "market", "strategy"}
            and data["format"] == FORMAT and data["lineage"] == store.pin(lineage)
            and data["market"].keys() == {"days", "tables"}
            and canonical_json(data) == log.read(saved) and str(date.fromisoformat(data["close"])) == data["close"])
    return data


def references(shared, digest, lineage):
    selected = select(shared, digest, lineage)
    with TemporaryDirectory(dir="/var/tmp") as temp:
        data = manifest(Path(temp), shared, digest, lineage)
    require(selected["close"] == data["close"])
    frames = {digest, store.pin(data["epoch"])}
    days = {}
    for row in data["market"]["days"]:
        day = date.fromisoformat(row["session"])
        require(day not in days and str(day) == row["session"] and row.keys() == {"session", "sha256"})
        store.check_day(shared, day, row["sha256"])
        frames.add(row["sha256"])
        days[day] = row["sha256"]
    return frames, days


def copy_frames(shared, output, frames, days):
    """Use only generated names. No recursive copy or fallback to the full directory."""
    for digest in sorted(frames):
        name = f"{store.pin(digest)}.aegis"
        info = envelope._regular(shared / name, envelope._LIMIT)
        with envelope._create(output / name) as out:
            require(envelope._snapshot(shared / name, info, out) == digest)
            out.flush()
            os.fsync(out.fileno())
    for day, digest in days.items():
        store.pin_day(output, day, digest)
    rc1_files.sync(output)


def inventory(shared, private=None):
    """Read-only diagnostics. Count unexpected entries without exposing their names."""
    report = dict(status="inventory", trading_enabled=False, committed=0, invalid=0, incomplete=0,
                  unreferenced=0, unexpected=0, unreferenced_days=0)
    known = {}
    for folder, kind in ((shared, "shared"), (private, "private")):
        if folder is None:
            continue
        envelope._private(folder)
        store.outside(folder)
        if not os.path.lexists(folder / store.ROLE):
            report["incomplete"] += 1
            continue
        store.role(folder, kind)
        refs, dates, frames, pins = set(), set(), set(), set()
        for item in folder.iterdir():
            name = item.name
            if name == store.ROLE:
                continue
            if re.fullmatch(r"[a-f0-9]{64}\.aegis", name):
                frames.add(name[:64])
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}\.sha256", name) and kind == "shared":
                pins.add(name[:10])
            elif re.fullmatch(r"[a-f0-9]{64}\.verified\.json", name):
                digest = name[:64]
                try:
                    result = _read(folder, digest)
                    if kind == "shared":
                        objects, days = references(shared, digest, result["lineage"])
                        refs.update(objects)
                        dates.update(map(str, days))
                        known[digest] = result
                    else:
                        selected = known[result["shared_sha256"]]
                        require(all(result[k] == v for k, v in selected.items()))
                        require(result["source_sha256"] == digest)
                        refs.add(store.pin(result["account_sha256"]))
                    report["committed"] += 1
                except (OSError, KeyError, TypeError, AttributeError, ValueError):
                    report["invalid"] += 1
            elif name.startswith("tmp") or name in store.PENDING:
                report["incomplete"] += 1
            else:
                report["unexpected"] += 1
        report["unreferenced"] += len(frames - refs)
        report["unreferenced_days"] += len(pins - dates)
        for ref in refs:
            try:
                frame = folder / f"{ref}.aegis"
                require(envelope._snapshot(frame, envelope._regular(frame, envelope._LIMIT), None) == ref)
            except (OSError, ValueError):
                report["invalid"] += 1
    report["attention"] = any(report[k] for k in ("invalid", "incomplete", "unreferenced",
                                                  "unreferenced_days", "unexpected"))
    return report
