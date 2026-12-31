"""Fixed held subprocess modes. Only reviewed modules and Shared files reach scratch."""
import json
import os
from pathlib import Path
import re
import resource
import sys


HOME = Path("/home/stocker-testudo")
KIT = HOME / "testudo/release-0a1c5525d"
LIMIT = 384 << 20
MODULES = {
    "project": {"projection.py"},
    "observe": {"observer.py", "sizing.py"},
    "session": {"observer.py", "session.py"},
    "opening": {"observer.py", "sizing.py", "guard.py", "opening.py"},
}
SHARED = re.compile(r"(?:aegis-archive\.role|[0-9]{4}-[0-9]{2}-[0-9]{2}\.sha256|[0-9a-f]{64}\.(?:aegis|verified\.json))")


def require(ok):
    if not ok:
        raise ValueError("Observation blocked")


def read_exact(pipe, length):
    require(0 < length <= LIMIT)
    value = pipe.read(length)
    require(len(value) == length)
    return value


def read_set(pipe, folder, allowed, budget):
    count = int.from_bytes(read_exact(pipe, 4))
    require(0 < count <= 5000)
    folder.mkdir(mode=0o700)
    for _ in range(count):
        name = read_exact(pipe, read_exact(pipe, 1)[0]).decode("ascii")
        require(allowed(name))
        size = int.from_bytes(read_exact(pipe, 4))
        budget -= size
        require(budget >= 0)
        with (folder / name).open("xb") as stream:
            require(0 < size <= LIMIT)
            while size:
                block = min(size, 1 << 20)
                stream.write(read_exact(pipe, block))
                size -= block
    return budget


def run(root, mode, pipe):
    previous = sys.path[:]
    try:
        return _run(root, mode, pipe)
    finally:
        sys.path[:] = previous


def _run(root, mode, pipe):
    from stocker_batch.json_fields import unique_keys

    require(mode in MODULES)
    header = json.loads(read_exact(pipe, int.from_bytes(read_exact(pipe, 2))), object_pairs_hook=unique_keys)
    offline = mode == "project"
    require(header.keys() == ({"pins"} if offline else {"provider", "expected"}))
    names = MODULES[mode]
    package = root / "aegis_ira"
    remaining = read_set(pipe, package, names.__contains__, LIMIT)
    require({item.name for item in package.iterdir()} == names)
    sys.path.insert(0, str(root))
    if offline:
        shared = root / "shared"
        read_set(pipe, shared, SHARED.fullmatch, remaining + (2 << 30) - LIMIT)
        require(not pipe.read(1))
        from aegis_ira.projection import project
        return project(shared, header["pins"])

    size = int.from_bytes(read_exact(pipe, 4))
    require(0 < size <= 512 << 10)
    model = json.loads(read_exact(pipe, size), object_pairs_hook=unique_keys)
    require(not pipe.read(1))
    if mode == "session":
        from aegis_ira.session import read_report
        return read_report(header["provider"], header["expected"], model)
    if mode == "opening":
        from aegis_ira.opening import observe
        return observe(header["provider"], header["expected"], model)
    from aegis_ira.observer import observe
    from aegis_ira.sizing import rehearse
    return observe(header["provider"], header["expected"], model, rehearse)


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    mode, = sys.argv[1:]
    require(mode in MODULES and __debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode
            and os.getuid() == os.geteuid() == 1002 and os.getgid() == os.getegid() == 1003
            and Path(sys.executable) == KIT / ".venv/bin/python" and Path.home() == HOME
            and not Path("/proc/sys/fs/binfmt_misc/WSLInterop").exists()
            and not any(re.match(r"/mnt/[a-z](?:/|$)", line.split()[4])
                        for line in Path("/proc/self/mountinfo").read_text().splitlines()))
    sys.path.insert(0, str(KIT / "rebuild"))
    from aegis_backup import portable, recovery
    if mode == "project":
        require([line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"])
        sys.addaudithook(portable._offline)
    with recovery._scratch() as root:
        payload = json.dumps(run(root, mode, sys.stdin.buffer), allow_nan=False, separators=(",", ":")).encode("ascii")
        require(len(payload) <= {"project": 512 << 10, "opening": 8192}.get(mode, 1024))
    sys.stdout.buffer.write(payload)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit(1)
