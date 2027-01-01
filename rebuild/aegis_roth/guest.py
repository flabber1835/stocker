"""One bounded pipe transaction in a disposable working directory of the held guest."""
from datetime import date, timedelta, timezone, datetime
from functools import partial
import gzip
from hashlib import sha256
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
ISSUER = "issuer-reference.json"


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
            check(0 < size <= LIMIT)
            while size:
                length = min(size, 1 << 20)
                target.write(exact(pipe, length))
                size -= length
    return folder


def checkpoint(output, stage, row, payload):
    limit = {"native": 256 << 20, "context": 16 << 20}
    check(stage in limit and 0 < len(payload) <= limit[stage])
    header = dict(stage=stage, session=row["session"], receipt_sha256=row["receipt_sha256"], digest=row["digest"],
                  size=len(payload), sha256=sha256(payload).hexdigest())
    raw = json.dumps(header, allow_nan=False, separators=(",", ":")).encode("ascii")
    check(0 < len(raw) <= 1024)
    for block in (len(raw).to_bytes(4), raw, payload):
        check(output.write(block) == len(block))
    output.flush()


def send(output, result, folder, names, *, labels=None):
    raw = json.dumps(result, allow_nan=False, separators=(",", ":")).encode("ascii")
    output.write(len(raw).to_bytes(4))
    output.write(raw)
    if labels is not None:
        check(names == DAY and 0 < len(labels) <= 2 << 20)
        names = names | {"labels.json"}
    output.write(len(names).to_bytes(4))
    for name in sorted(names):
        payload = labels if name == "labels.json" else (folder / name).read_bytes()
        output.write(len(name).to_bytes(1) + name.encode("ascii") + len(payload).to_bytes(4))
        output.write(payload)


def members(shared, receipt):
    from aegis_backup import archive_commit as commit, archive_store as store
    digest = receipt["shared_sha256"]
    frames, days = commit.references(shared, digest, receipt["lineage"])
    return {store.ROLE, commit.path(shared, digest).name} | {
        f"{x}.aegis" for x in frames
    } | {f"{x}.sha256" for x in days}


def following(close):
    from stocker_batch.planning import closing_calendar
    calendar = closing_calendar(close)
    day = calendar.next_session(close).date()
    due = calendar.session_close(day).to_pydatetime() + timedelta(minutes=45)
    return str(day), int(due.timestamp() * 1000)


def describe(receipt):
    day, deadline = following(date.fromisoformat(receipt["close"]))
    check(receipt["status"] == "verified" and receipt["recovery_hold"] is True
          and receipt["trading_enabled"] is False and receipt["voters"] == 60
          and type(receipt["books"]) is int and 60 <= receipt["books"] <= 1000
          and type(receipt["target"]) in (int, float) and 0 <= receipt["target"] <= 1)
    return dict(receipt, next=day, deadline=deadline)


def acquire(root, shared, pins, frame, due, provider, *, pending=None, retain=None):
    from aegis_backup import archive, archive_days, archive_store as store, portable
    from deploy import aegis_ownership, aegis_context
    from stocker_batch.planning import closing_calendar
    from stocker_batch import aegis_journal as log, testudo_evidence
    from aegis_roth.collect import collect
    from aegis_roth.provider import MarketProvider

    check(provider.keys() == {"key", "secret"})
    previous = closing_calendar(due).previous_session(due).date()
    held = root / "held"
    offline = True
    def guard(event, args):
        if offline:
            portable._offline(event, args)
    sys.addaudithook(guard)
    if pending is None:
        check(str(previous) == pins["close"])
        archive.restore(shared, pins["shared_sha256"], pins["lineage"], retain=held)
        day_pin = store.pin((shared / f"{previous}.sha256").read_text().removesuffix("\n"))
        source = root / "previous"
        store.open_into(shared, day_pin, source)
        checkpoint = log.read(held / "replay/latest.gz")
        check(checkpoint[:64] == pins["lineage"].encode())
        state = log.unpack(checkpoint[64:])
        unheld = partial(aegis_ownership.proof, held / "epoch/snapshot.zip", held / "replay", state,
                         lineage=pins["lineage"])
    else:
        # A queued frame is only a native predecessor for acquisition. Never
        # manufacture yesterday's portfolio or use an older one as a proxy.
        check(str(previous) > pins["close"])
        source, state, unheld = pending, None, None
    row, context = archive_days._read(source, previous)
    record = testudo_evidence._decode(*row[:3], gzip.decompress(row[3]))
    terms = aegis_context.decode(context, previous, record) if context else ()
    prior = terms[2].get("reference") if len(terms) == 3 else None
    issuer = root / "aegis_roth" / ISSUER
    if prior is None and pending is None and issuer.exists():
        from aegis_roth.collect import previous_reference
        prior = previous_reference(held / "replay/context")
    warnings, labels = {}, {}
    offline = False
    digest = collect(record, state, due, frame, provider=MarketProvider(provider["key"], provider["secret"]),
                     unheld=unheld, issuer=issuer if issuer.exists() else None, prior_reference=prior,
                     warnings=warnings, labels=labels, **({"retain": retain} if retain is not None else {}))
    check({p.name for p in frame.iterdir()} == DAY)
    after, deadline = following(due)
    data = json.dumps(labels, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return (dict(digest=digest, captured=str(due), after=after, deadline=deadline, warnings=warnings),
            data if labels and len(data) <= 2 << 20 else None)


def check_access(provider, day):
    from aegis_roth.collect import inventory
    from deploy import aegis_context as context
    from stocker_batch.planning import closing_calendar

    calendar = closing_calendar(day)
    prior = calendar.previous_session(day).date()
    inventory(provider)
    host, path = next(context._targets(prior, calendar.previous_session(prior).date(),
                                       calendar.session_close(day).to_pydatetime()))
    check(host == context._DATA and context._bars(provider.market(path), prior, day))
    return dict(status="observed", close=str(day))


def seed_page(shared, names, offset, maximum=96 << 20):
    # The enrollment hash fixes both the manifest and its sorted references.
    import hashlib
    inventory = sorted(names)
    check(type(offset) is int and 0 <= offset < len(inventory) <= 5000)
    fingerprint = hashlib.sha256("\n".join(inventory).encode("ascii")).hexdigest()
    size, page = 0, []
    for name in inventory[offset:]:
        length = (shared / name).stat().st_size
        check(0 < length < LIMIT - 4096)
        if page and size + length > maximum:
            break
        size += length
        page.append(name)
    return dict(offset=offset, count=len(inventory), fingerprint=fingerprint), page


def additions(before, after, receipt, result, due, frame_pin):
    old, new = receipt["shared_sha256"], result["shared_sha256"]
    keep = before - {old + ".aegis", old + ".verified.json"}
    extra = {new + ".aegis", new + ".verified.json", str(due) + ".sha256", frame_pin + ".aegis"}
    check(len(keep) + 2 == len(before) and len(extra) == 4 and not keep & extra and keep | extra == after)
    return extra


def run(root, action, pipe, output):
    previous = sys.path[:]
    try:
        return _run(root, action, pipe, output)
    finally:
        sys.path[:] = previous


def _run(root, action, pipe, output):
    from aegis_backup import archive, archive_commit as commit, envelope, roth_guest
    from deploy import testudo_host
    from stocker_batch.json_fields import unique_keys

    header = json.loads(exact(pipe, int.from_bytes(exact(pipe, 2))), object_pairs_hook=unique_keys)
    options = {}
    if "retention" in header:
        version = header.pop("retention")
        check(action == "collect" and header.get("probe") is False and type(version) is int and version == 1)
        options["retain"] = partial(checkpoint, output)
    paged = action == "seed" and header.keys() == {"pins", "offset"}
    check(paged or header.keys() == ({"pins", "provider", "probe"} if action == "collect" else {"pins"}))
    pins = header["pins"]
    check(pins.keys() == {"shared_sha256", "lineage", "close"})
    budget = [LIMIT]
    modules = {"advance.py"} if action == "advance" else (
        {"collect.py", "provider.py"} if action == "collect" else set())
    allowed = modules | {ISSUER} if action == "collect" and header["probe"] is False else modules
    package = receive(pipe, root / "aegis_roth", allowed.__contains__, budget)
    check(modules <= {p.name for p in package.iterdir()})
    sys.path.insert(0, str(root))
    budget[0] += (2 << 30) - LIMIT
    shared = receive(pipe, root / "shared", OBJECT.fullmatch, budget)
    budget[0] = min(budget[0], LIMIT)
    frame = receive(pipe, root / "day", DAY.__contains__, budget)
    present = {p.name for p in frame.iterdir()}
    check(not pipe.read(1) and (present == DAY if action == "advance" else
          not present or action == "collect" and header["probe"] is False and present == DAY))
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
    names = members(shared, receipt)
    check(receipt["close"] == pins["close"] and {p.name for p in shared.iterdir()} == names)
    if paged:
        page, batch = seed_page(shared, names, header["offset"])
        # The host verifies a detached copy of the entire seed before committing.
        send(output, dict(describe(receipt), page=page), shared, batch)
        return
    if action in ("seed", "restore"):
        verified = archive.restore(shared, pins["shared_sha256"], pins["lineage"])
        send(output, describe(verified), shared, members(shared, verified) if action == "seed" else set())
        return
    current = testudo_host._due(datetime.now(timezone.utc))
    due = date.fromisoformat(describe(receipt)["next"])
    check(due <= current)
    if action == "collect":
        pending = None
        if present:
            check(due < current)
            pending, frame = frame, root / "new"
            frame.mkdir(mode=0o700)
        else:
            check(due == current)
        result, labels = acquire(root, shared, pins, frame, current, header["provider"], pending=pending, **options)
        if pending is not None:
            result["predecessor"] = envelope.frame_digest(pending)
        send(output, result, frame, DAY, labels=labels)
        return
    from aegis_roth.advance import advance
    check(action == "advance")
    result = advance(shared, pins, frame, due)
    digest = envelope.frame_digest(frame)
    check((digest + "\n").encode("ascii") == (shared / f"{due}.sha256").read_bytes())
    extra = additions(names, members(shared, result), receipt, result, due, digest)
    send(output, describe(result), shared, extra)


# Begin daily reader
def install_reader(stream):
    """Mount a closed list of authenticated modules for this process only."""
    import atexit
    from hashlib import sha256
    from tempfile import TemporaryDirectory
    from importlib import import_module

    names = ("aegis_capture/daily.py", "aegis_capture/rate_rule.py", "aegis_capture/watch.py",
             "deploy/aegis_cold_journal.py", "deploy/aegis_daily.py",
             "stocker_batch/aegis_journal.py", "stocker_batch/aegis_reviewed.py")
    expected = "9c87d2b7508ed93ff19a8c2f22df9bb92e639579c90e092decc00d3506d6a863"
    count = int.from_bytes(stream.read(4), "big")
    if not 0 < count <= 1 << 20:
        raise ValueError("Invalid reader size")
    raw = stream.read(count)
    if len(raw) != count or sha256(raw).hexdigest() != expected:
        raise ValueError("Unverified reader")
    files = json.loads(raw)
    if tuple(files) != names:
        raise ValueError("Unexpected reader contents")
    work = TemporaryDirectory(prefix="held-reader-")
    atexit.register(work.cleanup)
    root = Path(work.name)
    for name in names:
        target = root / name
        target.parent.mkdir(mode=0o700, exist_ok=True)
        target.write_bytes(files[name].encode("utf-8"))
    for package in ("deploy", "stocker_batch"):
        module = import_module(package)
        module.__path__ = [str(root / package), *module.__path__]
    (root / "aegis_capture/__init__.py").touch(mode=0o600)
    sys.path.insert(0, str(root))
    for name in names:
        key = name[:-3].replace("/", ".")
        if Path(import_module(key).__file__) != root / name:
            raise ValueError("Mixed reader versions")
# End daily reader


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
