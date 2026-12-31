"""One bounded pipe transaction in a disposable working directory of the held guest."""
from datetime import date, timedelta, timezone, datetime
import gzip
import json
import os
from pathlib import Path
import re
import resource
import sys

HOME = Path("/home/stocker-testudo")
KIT = HOME / "testudo/release-0a1c5525d"
LIMIT = 384 << 20
OBJECT = re.compile(r"(?:aegis-archive\.role|\d{4}-\d{2}-\d{2}\.sha256|[0-9a-f]{64}\.(?:aegis|verified\.json))", re.ASCII)
DAY = {"observation.gz", "context.json", "day.json"}


def check(ok):
    if not ok:
        raise ValueError("Invalid market transfer")


def exact(pipe, length):
    check(type(length) is int and 0 < length <= LIMIT)
    data = pipe.read(length)
    check(len(data) == length)
    return data


def receive(pipe, folder, allowed, budget):
    # No tar, path, owner or file mode supplied by the other side.
    count = int.from_bytes(exact(pipe, 4))
    check(count <= 5000)
    folder.mkdir(mode=0o700)
    for _ in range(count):
        name = exact(pipe, exact(pipe, 1)[0]).decode("ascii")
        check(allowed(name))
        size = int.from_bytes(exact(pipe, 4))
        budget[0] -= size
        check(budget[0] >= 0)
        with (folder / name).open("xb") as target:
            target.write(exact(pipe, size))
    return folder


def send(output, result, folder, names):
    raw = json.dumps(result, allow_nan=False, separators=(",", ":")).encode("ascii")
    output.write(len(raw).to_bytes(4))
    output.write(raw)
    output.write(len(names).to_bytes(4))
    for name in sorted(names):
        payload = (folder / name).read_bytes()
        output.write(len(name).to_bytes(1) + name.encode("ascii") + len(payload).to_bytes(4))
        output.write(payload)


def members(shared, receipt):
    from aegis_backup import archive_commit as commit, archive_store as store
    digest = receipt["shared_sha256"]
    frames, days = commit.references(shared, digest, receipt["lineage"])
    return {store.ROLE, commit.path(shared, digest).name} | {
        f"{x}.aegis" for x in frames
    } | {f"{x}.sha256" for x in days}


def describe(receipt):
    from stocker_batch.planning import closing_calendar
    close = date.fromisoformat(receipt["close"])
    calendar = closing_calendar(close)
    day = calendar.next_session(close).date()
    due = calendar.session_close(day).to_pydatetime() + timedelta(minutes=45)
    check(receipt["status"] == "verified" and receipt["recovery_hold"] is True
          and receipt["trading_enabled"] is False and receipt["voters"] == 60
          and type(receipt["books"]) is int and 60 <= receipt["books"] <= 1000
          and type(receipt["target"]) in (int, float) and 0 <= receipt["target"] <= 1)
    return dict(receipt, next=str(day), deadline=int(due.timestamp() * 1000))


def acquire(root, shared, pins, frame, due, provider):
    from functools import partial
    from aegis_backup import archive, archive_days, archive_store as store, portable
    from deploy import aegis_ownership
    from stocker_batch import aegis_journal as log, testudo_evidence
    from aegis_roth.collect import collect
    from aegis_roth.provider import MarketProvider

    previous = date.fromisoformat(pins["close"])
    held = root / "held"
    offline = True
    def guard(event, args):
        if offline:
            portable._offline(event, args)
    sys.addaudithook(guard)
    archive.restore(shared, pins["shared_sha256"], pins["lineage"], retain=held)
    day_pin = store.pin((shared / f"{previous}.sha256").read_text().removesuffix("\n"))
    source = root / "previous"
    store.open_into(shared, day_pin, source)
    row, _ = archive_days._read(source, previous)
    record = testudo_evidence._decode(*row[:3], gzip.decompress(row[3]))
    checkpoint = log.read(held / "replay/latest.gz")
    check(checkpoint[:64] == pins["lineage"].encode() and provider.keys() == {"key", "secret"})
    state = log.unpack(checkpoint[64:])
    unheld = partial(aegis_ownership.proof, held / "epoch/snapshot.zip", held / "replay", state,
                     lineage=pins["lineage"])
    offline = False
    collect(record, state, due, frame, provider=MarketProvider(provider["key"], provider["secret"]), unheld=unheld)
    check({p.name for p in frame.iterdir()} == DAY)


def check_access(provider, day):
    from deploy import aegis_context as context
    from stocker_batch import figi
    from stocker_batch.json_fields import unique_keys
    from stocker_batch.planning import closing_calendar

    calendar = closing_calendar(day)
    prior = calendar.previous_session(day).date()
    check(figi.inventory(json.loads(provider.listings(), object_pairs_hook=unique_keys)))
    host, path = next(context._targets(prior, calendar.previous_session(prior).date(),
                                       calendar.session_close(day).to_pydatetime()))
    check(host == context._DATA and context._bars(provider.market(path), prior, day))
    return dict(status="observed", close=str(day))


def run(root, action, pipe, output):
    from aegis_backup import archive, archive_commit as commit, envelope, roth_guest
    from deploy import testudo_host
    from stocker_batch.json_fields import unique_keys

    header = json.loads(exact(pipe, int.from_bytes(exact(pipe, 2))), object_pairs_hook=unique_keys)
    check(header.keys() == ({"pins", "provider", "probe"} if action == "collect" else {"pins"}))
    pins = header["pins"]
    check(pins.keys() == {"shared_sha256", "lineage", "close"})
    budget = [LIMIT]
    modules = {"advance.py"} if action == "advance" else (
        {"collect.py", "provider.py"} if action == "collect" else set())
    package = receive(pipe, root / "aegis_roth", modules.__contains__, budget)
    check({p.name for p in package.iterdir()} == modules)
    sys.path.insert(0, str(root))
    shared = receive(pipe, root / "shared", OBJECT.fullmatch, budget)
    frame = receive(pipe, root / "day", DAY.__contains__, budget)
    check(not pipe.read(1) and {p.name for p in frame.iterdir()} == (DAY if action == "advance" else set()))
    if action == "collect":
        check(type(header["probe"]) is bool)
        if header["probe"]:
            from aegis_roth.provider import MarketProvider
            check(not any(shared.iterdir()) and header["provider"].keys() == {"key", "secret"})
            key = header["provider"]
            result = check_access(MarketProvider(key["key"], key["secret"]), date.fromisoformat(pins["close"]))
            send(output, result, shared, set())
            return
    if action == "seed":
        check(not any(shared.iterdir()) and pins == roth_guest._pins(HOME / "inputs/pins.json"))
        shared = HOME / "inputs/shared"
    receipt = commit.select(shared, pins["shared_sha256"], pins["lineage"])
    check(receipt["close"] == pins["close"] and {p.name for p in shared.iterdir()} == members(shared, receipt))
    if action in ("seed", "restore"):
        verified = archive.restore(shared, pins["shared_sha256"], pins["lineage"])
        send(output, describe(verified), shared, members(shared, verified) if action == "seed" else set())
        return
    current = testudo_host._due(datetime.now(timezone.utc))
    due = date.fromisoformat(describe(receipt)["next"])
    check(due <= current)
    if action == "collect":
        check(due == current)
        acquire(root, shared, pins, frame, due, header["provider"])
        send(output, {"digest": envelope.frame_digest(frame)}, frame, DAY)
        return
    from aegis_roth.advance import advance
    check(action == "advance")
    result = advance(shared, pins, frame, due)
    check(envelope.frame_digest(frame) == (shared / f"{due}.sha256").read_text().removesuffix("\n"))
    send(output, describe(result), shared, members(shared, result))


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    action, = sys.argv[1:]
    check(action in ("seed", "restore", "collect", "advance")
          and os.getuid() == os.geteuid() == 1002 and os.getgid() == os.getegid() == 1003
          and __debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
          and Path(sys.executable) == KIT / ".venv/bin/python" and Path.home() == HOME
          and not Path("/proc/sys/fs/binfmt_misc/WSLInterop").exists()
          and not any(re.match(r"/mnt/[a-z](?:/|$)", line.split()[4])
                      for line in Path("/proc/self/mountinfo").read_text().splitlines()))
    sys.path.insert(0, str(KIT / "rebuild"))
    from aegis_backup import portable, recovery
    if action != "collect":
        check([line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"])
        sys.addaudithook(portable._offline)
    with recovery._scratch() as root:
        run(root, action, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit(1)
