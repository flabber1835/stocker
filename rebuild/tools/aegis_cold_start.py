"""Rebuild Aegis Max from verified history and qualify it unless publication is requested."""

import argparse
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import subprocess
import sys


HOME = "/home/stocker-testudo"
RUNTIME = HOME + "/testudo/release-0a1c5525d/.venv/bin/python"
ACTIONS = ("qualify", "initialize", "replace")


def _mounted(path):
    """Translate a resolved, local Windows drive without using a shell."""
    absolute = PureWindowsPath(path)
    if (not absolute.is_absolute() or not re.fullmatch("[a-zA-Z]:", absolute.drive)
            or ".." in absolute.parts or re.search(r"[\x00-\x1f]", str(absolute))):
        raise ValueError("Expected a local drive path")
    return str(PurePosixPath("/mnt", absolute.drive[0].lower(), *absolute.parts[1:]))


def _commands(root, action, v5, research, repo, output, pin, authority):
    if action not in ACTIONS or not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("Expected a cold start action and SHA-256 mandate digest")
    if (action == "initialize") != (authority is not None):
        raise ValueError("Only initialize requires a private Linux authority file")
    if authority is not None:
        path = PurePosixPath(authority)
        if (path.anchor != "/" or not path.name or ".." in path.parts or str(path) != authority
                or re.search(r"[\\:\x00-\x1f]", authority)):
            raise ValueError("Expected an absolute, normalized Linux authority file path")
    local = [sys.executable, "-IB"]
    epoch = [*local, str(root / "tools/aegis_cold_epoch.py"), "--v5", str(v5),
             "--research", str(research), "--repo", str(repo), "--output", str(output / "epoch")]
    releases = [*local, str(root / "tools/aegis_cold_release.py"), "--repo", str(repo),
                "--output", str(output / "releases")]
    host = ["wsl.exe", "-d", "Ubuntu", "-u", "stocker-testudo", "--exec", "/usr/bin/env", "-i",
            "HOME=" + HOME, "PATH=/usr/bin:/bin", "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1",
            RUNTIME, "-IB", _mounted(root / "deploy/aegis_cold_host.py"), action,
            "--epoch", _mounted(output / "epoch"), "--releases", _mounted(output / "releases"), "--pin", pin]
    if authority is not None:
        host.extend(["--authority", authority])
    return epoch, releases, host


def _run(output, commands):
    """Reserve one new staging directory. Each successful process starts the next one."""
    output.mkdir(mode=0o700, exist_ok=False)
    allowed = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "PROGRAMFILES", "PROGRAMFILES(X86)",
               "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "COMSPEC"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    for command in commands:
        subprocess.run(command, check=True, env=env, stdin=subprocess.DEVNULL, shell=False)


def _parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", nargs="?", default="qualify", choices=ACTIONS)
    for key in ("v5", "research", "repo", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--pin", required=True, help="Expected SHA-256 of the private mandate")
    parser.add_argument("--authority", help="Absolute Linux path for initialize only")
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse(argv)
    if os.name != "nt" or not (__debug__ and sys.flags.isolated and sys.flags.dont_write_bytecode):
        print("Run on Windows with python -IB and no optimization", file=sys.stderr)
        return 1
    try:
        if os.path.lexists(args.output):
            raise ValueError("Output already exists")
        output = args.output.resolve()
        root = Path(__file__).resolve(strict=True).parents[1]
        commands = _commands(root, args.action, args.v5.resolve(strict=True), args.research.resolve(strict=True),
                             args.repo.resolve(strict=True), output, args.pin, args.authority)
        _run(output, commands)
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("Aegis Max cold start stopped. Check the failed step before retrying.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
