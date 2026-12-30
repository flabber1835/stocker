"""Data-only Linux endpoint for a single AegisSvc backup request."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import resource
import sys
from tempfile import TemporaryDirectory
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive_lock, envelope, portable, publish, recovery, run
from deploy import aegis_daily as daily
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys


ROOT = Path("/mnt/c/ProgramData/AegisMaxTransfer53")
FULL = "full.aegis"
LIMIT = 40 * 60


def _directory(folder, names=None):
    require(folder.resolve(strict=True) == folder and folder.is_dir())
    if names is not None:
        missing = set(names)
        for item in folder.iterdir():
            require(item.name in missing)
            missing.remove(item.name)
        require(not missing)


def _small(path):
    out = BytesIO()
    envelope._snapshot(path, envelope._regular(path, 256, private=False), out)
    return out.getvalue()


def _json(value):
    return json.dumps(value, separators=(",", ":")).encode("ascii")


def _request():
    _directory(ROOT / "Inbox")
    _directory(ROOT / "Outbox")
    body = _small(ROOT / "Inbox/request.json")
    request = json.loads(body.decode("ascii"), object_pairs_hook=unique_keys)
    require(isinstance(request, dict) and body == _json(request) and request.keys() == {"id", "started"}
            and isinstance(request["id"], str) and re.fullmatch(r"[a-f0-9]{32}", request["id"])
            and type(request["started"]) is int)
    age = int(time.time()) - request["started"]
    require(0 <= age <= 120)
    return request["id"], body, time.monotonic() + LIMIT - age


def _emit(path, value):
    data = _json(value)
    require(len(data) < 8 << 20 and not os.path.lexists(path))
    _directory(path.parent)
    pending = path.with_suffix(".partial")
    with envelope._create(pending) as stream:
        require(stream.write(data) == len(data))
        stream.flush()
        os.fsync(stream.fileno())
    pending.rename(path)
    return len(data), sha256(data).hexdigest()


def _split(source, target, files, *, export):
    # Only the locally generated plan supplies paths, sizes and digests.
    areas = {row["area"] for row in files}
    require(areas in ({publish.SHARED}, {publish.SHARED, publish.PAPER}))
    account = publish.PAPER in areas
    _directory(source, {"Shared", "Accounts"} if account else {"Shared"})
    target.mkdir(mode=0o700)
    if account:
        _directory(source / "Accounts", {"PAPER"})
        (target / "Accounts").mkdir(mode=0o700)
    for area in sorted(areas):
        entries = [row for row in files if row["area"] == area]
        expected = {row["name"]: row["sha256"] for row in entries}
        require(len(entries) == len(expected) and all(re.fullmatch(r"[a-z0-9][a-z0-9.-]*", k) for k in expected))
        _directory(source / area, expected)
        (target / area).mkdir(mode=0o700)
        publish._copy(source / area, target / area, expected, area=area if export else None,
                      sizes={row["name"]: row["bytes"] for row in entries})


class Exchange:
    def __init__(self):
        self.key, self.request, self.deadline = _request()
        self.source = ROOT / "Inbox" / self.key
        self.output = ROOT / "Outbox" / self.key
        self.sent = {}

    def check(self):
        require(time.monotonic() < self.deadline and _small(ROOT / "Inbox/request.json") == self.request)
        _directory(self.source)
        _directory(self.output)

    def respond(self, name, data, *, before=None):
        self.check()
        if before:
            require(not os.path.lexists(self.source / before))
        self.sent[self.output / name] = _emit(self.output / name, data)

    def wait(self, name):
        marker = self.source / name
        while True:
            self.check()
            if os.path.lexists(marker):
                require(_small(marker) == self.key.encode("ascii"))
                return
            time.sleep(1)

    def clean(self):
        # Do not traverse or delete anything the service wrote. Retain any
        # unexpected output and fail the acknowledgement if a file changed.
        dirs = [self.output / name for name in ("split/Accounts/PAPER", "split/Accounts", "split/Shared", "split")]
        for folder in [self.output, *dirs]:
            _directory(folder, {p.name for p in [*self.sent, *dirs] if p.parent == folder})
        for path, (size, digest) in self.sent.items():
            info = envelope._regular(path, size, private=False)
            require(info.st_size == size and envelope._snapshot(path, info, None) == digest)
        self.check()
        for path in self.sent:
            path.unlink()
        for folder in [*dirs, self.output]:
            folder.rmdir()

    def transfer(self, scratch):
        self.check()
        _directory(self.source, set())
        sealed = run._seal(scratch / FULL)
        sha, lineage = sealed["sha256"], sealed["lineage"]
        item, = publish._copy(scratch, self.output, {FULL: sha}, area="full")
        self.sent[self.output / FULL] = (item["bytes"], sha)
        self.respond("sealed.json", sealed, before="full.ready")
        self.wait("full.ready")

        readback = scratch / "readback"
        readback.mkdir(mode=0o700)
        publish._copy(self.source, readback, {FULL: sha}, sizes={FULL: item["bytes"]})
        path = readback / FULL
        try:
            result = recovery.drill(path, sha)
        except Exception:
            # The sealed bytes are authenticated. Only a market-only
            # generation may be salvaged from a failed account drill.
            result = {"status": "failed"}
        market = result["status"] == "failed"
        if not market:
            require(result["status"] == "verified" and result["comparison"] == "offline"
                    and result["trading_enabled"] is False and result["lineage"] == lineage
                    and result["close"] == sealed["close"] and result["held"] == sealed["held"])
        self.respond("drill.json", result)
        if not market and result["newer_evidence"]:
            return 2

        stage = scratch / "split"
        stage.mkdir(mode=0o700)
        plan = publish._prepare(stage, path, sha, lineage, market_only=market, native=True)
        require(plan["lineage"] == lineage and plan["source_sha256"] == sha and plan["close"] == sealed["close"]
                and plan["trading_enabled"] is False and (not market or plan["status"] == "market"))
        _split(stage, self.output / "split", plan["files"], export=True)
        for row in plan["files"]:
            self.sent[self.output / "split" / row["area"] / row["name"]] = row["bytes"], row["sha256"]
        self.respond("plan.json", plan, before="split.ready")
        if plan["status"] == "market":
            return 2
        self.wait("split.ready")
        returned = readback / "split"
        _split(self.source / "split", returned, plan["files"], export=False)
        verified = publish._verify(returned, sha, lineage, plan["shared_sha256"], plan["account_sha256"])
        require(verified["status"] == "verified" and verified["trading_enabled"] is False
                and verified["recovery_hold"] is True and verified["attention"] == plan["attention"]
                and all(verified[k] == plan[k] for k in
                        ("source_sha256", "lineage", "shared_sha256", "account_sha256", "close")))
        self.respond("verified.json", verified, before="done.ready")
        self.wait("done.ready")
        self.clean()
        return 2 if verified["attention"] else 0


def execute():
    with archive_lock.exclusive():
        exchange = Exchange()
        _directory(exchange.source, set())
        exchange.output.mkdir(mode=0o700)
        try:
            with TemporaryDirectory(dir="/var/tmp", prefix="aegis-handoff-") as tmp:
                return exchange.transfer(Path(tmp))
        except Exception:
            _emit(exchange.output / "failed.json", {"status": "failed"})
            raise


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        require(__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode and len(sys.argv) == 1
                and Path(sys.executable) == daily.RUNTIME and os.getuid() == os.geteuid() == 1002
                and Path.home() == daily.BASE.parent and envelope.STAGE is not None
                and not any(k.startswith(("PG", "APCA_", "ALPACA_", "STOCKER_")) for k in os.environ))
        if not os.path.lexists(ROOT / "Inbox/request.json"):
            return 0
        sys.addaudithook(portable._offline)
        return execute()
    except (Exception, KeyboardInterrupt):
        return 1


if __name__ == "__main__":
    sys.exit(main())
