"""Unprivileged Dell lab. Only authenticated code, a read-only snapshot and disposable state."""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HOME = "/home/stocker-testudo"
KIT = HOME + "/testudo/release-0a1c5525d"
EXPORT = Path("/mnt/c/ProgramData/AegisMarketLab564")
PACKAGES = "aegis_backup|aegis_capture|aegis_display|aegis_roth|deploy|stocker_batch"
LEAF = re.compile(rf"rebuild/(?:(?:{PACKAGES})/[a-zA-Z0-9_]+\.py"
                  r"|stocker_batch/aegis_(?:history|instruments|successions)\.json)")
START = """import sys
sys.path.insert(0, '/src/rebuild')
from aegis_capture import lab
"""
PROBE = START + """import os, pwd
from pathlib import Path
from aegis_backup import capture, database, portable, recovery
sys.addaudithook(portable._offline)
lab._isolation()
assert not Path('/mnt/c').exists() and not any(Path('/market').iterdir())
assert os.statvfs('/src').f_flag & os.ST_RDONLY
assert pwd.getpwuid(os.getuid()).pw_name == 'stocker-testudo'
with recovery._scratch() as scratch:
    with database._cluster(scratch, capture.BIN) as (cluster, owner):
        with database._connect(cluster, 'postgres', owner, readonly=True) as db:
            assert db.execute('SHOW listen_addresses').fetchone() == ('',)
assert not scratch.exists()
print('P566.ISOLATED', flush=True)
"""
RUN = START + "raise SystemExit(lab.main(sys.argv[1:]))"


def check(condition):
    if not condition:
        raise ValueError("Lab preflight refused")


def sources(archive, pin, output):
    """Extract only selected source modules from a pinned local git archive."""
    check(archive.is_file() and archive.stat().st_size <= 32 << 20)
    raw = archive.read_bytes()
    check(sha256(raw).hexdigest() == pin)
    with ZipFile(BytesIO(raw)) as bundle:
        check(sum(x.file_size for x in bundle.infolist()) <= 64 << 20)
        for item in bundle.infolist():
            if item.is_dir():
                continue
            check(LEAF.fullmatch(item.filename) and item.file_size <= 8 << 20)
            path = output / item.filename
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(bundle.read(item))
    check((output / "rebuild/aegis_capture/lab.py").is_file())


def command(work, market, args):
    result = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session",
        "--cap-drop", "ALL", "--clearenv", "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64", "--dev", "/dev", "--proc", "/proc",
        "--tmpfs", "/tmp", "--chdir", "/tmp", "--bind", str(work / "scratch"), "/var/tmp",
    ]
    for source, target in ((KIT + "/runtime", KIT + "/runtime"), (KIT + "/.venv", KIT + "/.venv"),
                           (work / "passwd", "/etc/passwd"), (work / "group", "/etc/group"),
                           (work / "src", "/src"), (market, "/market")):
        result.extend(["--ro-bind", str(source), target])
    for name, value in (("HOME", HOME), ("PATH", "/usr/bin:/bin"), ("LANG", "C.UTF-8"),
                        ("OPENBLAS_NUM_THREADS", "1"), ("OMP_NUM_THREADS", "1")):
        result.extend(["--setenv", name, value])
    return [*result, "--", KIT + "/.venv/bin/python", "-IB", "-c", RUN if args else PROBE, *args]


def run(archive, pin, *args):
    check(sys.flags.isolated and sys.flags.dont_write_bytecode and __debug__)
    check(os.getuid() == os.geteuid() == 1002 and os.getgid() == os.getegid() == 1003)
    check(not args or (len(args) == 2 and re.fullmatch("[a-f0-9]{64}", args[0])
                       and re.fullmatch(r"R565\|2[1-9]\|[01]{32}", args[1])
                       and args[1][8:17].find("1") == int(args[1][5:7]) - 21))
    check(shutil.disk_usage("/var/tmp").free >= 30 << 30)
    os.umask(0o077)
    with TemporaryDirectory(prefix="roth-lab-", dir="/var/tmp") as directory:
        work = Path(directory)
        (work / "scratch").mkdir()
        (work / "empty").mkdir()
        (work / "passwd").write_text(f"stocker-testudo:x:1002:1003::{HOME}:/bin/false\n")
        (work / "group").write_text("stocker-testudo:x:1003:\n")
        sources(Path(archive), pin, work / "src")
        clean = dict(env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL, cwd="/", close_fds=True)
        probe = subprocess.run(command(work, work / "empty", ()), **clean, stdout=subprocess.PIPE, timeout=90)
        check(probe.returncode == 0 and probe.stdout == b"P566.ISOLATED\n" and not any((work / "scratch").iterdir()))
        print("P566.ISOLATED", file=sys.stderr, flush=True)
        if not args:
            return 0
        check(EXPORT.resolve(strict=True) == EXPORT and EXPORT.is_dir())
        test = subprocess.run(command(work, EXPORT, args), **clean, capture_output=True, timeout=1800)
        check(re.fullmatch(rb"(?:P566\.1[0-5]\n){1,5}", test.stderr))
        ok = (test.returncode == 0 and test.stdout == args[1].encode()
              and test.stderr == b"P566.10\nP566.12\nP566.13\nP566.14\nP566.15\n"
              and not any((work / "scratch").iterdir()))
        check(ok or (test.returncode == 1 and re.fullmatch(rb"C566\.1[0-5]", test.stdout)))
    sys.stderr.buffer.write(test.stderr)
    sys.stdout.buffer.write(test.stdout + b"\n")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(run(*sys.argv[1:]))
    except (Exception, KeyboardInterrupt):
        sys.exit("C566.PREFLIGHT")
