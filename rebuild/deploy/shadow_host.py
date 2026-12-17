"""Render and validate RC1 user units. No installation or service management."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
from uuid import UUID


RELEASE = Path(__file__).resolve().parents[2]
BINDINGS = {"STOCKER_ALPACA_PAPER_KEY_ID", "STOCKER_ALPACA_PAPER_SECRET_KEY",
            "STOCKER_ALPACA_PAPER_ACCOUNT_ID"}


def require(condition):
    if not condition:
        raise ValueError("RC1 host validation failed")


def private(path, mode):
    info = path.lstat()
    require(path.resolve(strict=True) == path and info.st_uid == os.getuid()
            and info.st_mode == mode)


def settings(path):
    private(path, stat.S_IFREG | 0o600)
    result = {}
    for line in path.read_text().splitlines():
        assignment, = shlex.split(line)
        name, value = assignment.split("=", 1)
        require(name not in result and value.strip())
        result[name] = value
    require(result)
    return result


def inspect(release, state, revision):
    require(os.getuid() != 0 and re.fullmatch("[0-9a-f]{40}", revision))
    for path in (release, state, state / "data", state / "socket"):
        require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)))
        private(path, stat.S_IFDIR | 0o700)
    require(not (state.is_relative_to(release) or release.is_relative_to(state)))
    require((release / "REVISION").read_text().strip() == revision)
    private(state / "initialized", stat.S_IFREG | 0o600)
    require((state / "data/PG_VERSION").read_text().strip() == "16")
    require((state / "captures").resolve(strict=True) == state / "captures")
    require((state / "captures/reviews").resolve(strict=True) == state / "captures/reviews")
    shadow = settings(state / "shadow.env")
    account = shadow["STOCKER_RC1_SHADOW_ACCOUNT"]
    require(UUID(account).int and shadow == dict(
        STOCKER_PLANNING_DSN=f"postgresql://rc1_shadow@/planning?host={state}/socket",
        STOCKER_RC1_DIRECTORY=str(state / "captures"), STOCKER_RC1_SHADOW_ACCOUNT=account))

    pg = release / "runtime/pg16/bin"
    for name, expected in {"listen_addresses": "", "unix_socket_directories": str(state / "socket"),
                           "data_directory": str(state / "data"), "fsync": "on"}.items():
        value = subprocess.check_output(
            [pg / "postgres", "-D", state / "data", "-C", name],
            env={"PATH": "/usr/bin:/bin"}, text=True, stderr=subprocess.DEVNULL, timeout=10)
        require(value.rstrip("\n") == expected)
    control = subprocess.check_output([pg / "pg_controldata", state / "data"],
                                      env={"LC_ALL": "C"}, text=True, stderr=subprocess.DEVNULL, timeout=10)
    cluster = re.search(r"^Database system identifier: +([0-9]+)$", control, re.MULTILINE)
    require(cluster and re.search(r"^Data page checksum version: +1$", control, re.MULTILINE))
    identity = (cluster[1], sorted(shadow.items()))
    return shadow, sha256(repr(identity).encode()).hexdigest()


def stage(release, state, revision, destination):
    _, pin = inspect(release, state, revision)
    templates = release / "rebuild/deploy/rc1-shadow"
    destination.mkdir(mode=0o700, exist_ok=False)
    for unit in ("db.service", "alert.service", "shadow.service", "shadow.timer", "inventory.service", "inventory.timer"):
        name = "stocker-rc1-" + unit
        text = (templates / name).read_text()
        for key, value in (("@RELEASE@", str(release)), ("@STATE@", str(state)),
                           ("@SHA@", revision), ("@PIN@", pin)):
            text = text.replace(key, value)
        (destination / name).write_text(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("stage", "check", "run", "inventory"))
    parser.add_argument("revision")
    parser.add_argument("state", type=Path)
    parser.add_argument("argument", help="new staging directory or pinned settings digest")
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "stage":
        stage(RELEASE, args.state, args.revision, Path(args.argument))
        return 0
    shadow, pin = inspect(RELEASE, args.state, args.revision)
    require(pin == args.argument)
    if args.command == "check":
        return 0

    market = args.state / "market.env"
    bindings = settings(market) if os.path.lexists(market) else {}
    require(not bindings or bindings.keys() == BINDINGS)
    os.environ.clear()
    os.environ.update(shadow | bindings)
    sys.path.insert(0, str(RELEASE / "rebuild"))
    from stocker_batch.rc1_schedule import supervise

    if args.command == "inventory":
        return supervise(os.environ, inventory_only=True)
    return supervise(os.environ)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("RC1 shadow startup blocked. Check the private release and settings.", file=sys.stderr)
        raise SystemExit(1) from None
