"""Measure an idle Linux release from an independent trusted checkout."""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import stat


def _measure(root, *, internal_links):
    digest = sha256()
    if root.is_symlink() or not root.is_dir():
        raise ValueError

    def visit(path):
        info = path.lstat()
        mode = info.st_mode
        value = ""
        if stat.S_ISREG(mode):
            with path.open("rb") as source:
                value = file_digest(source, "sha256").hexdigest()
        elif stat.S_ISLNK(mode) and internal_links:
            if not path.resolve(strict=True).is_relative_to(root):
                raise ValueError
            value = os.readlink(path)
        elif not stat.S_ISDIR(mode):
            raise ValueError
        record = [str(path.relative_to(root)), mode, value]
        digest.update((json.dumps(record, ensure_ascii=True) + "\n").encode("ascii"))
        if stat.S_ISDIR(mode):
            for entry in sorted(path.iterdir()):
                visit(entry)

    visit(root)
    return digest.hexdigest()


def application(release):
    return _measure(release / "rebuild", internal_links=False)


def bundle(release, revision):
    if (not re.fullmatch("[0-9a-f]{40}", revision) or release.resolve(strict=True) != release
            or {p.name for p in release.iterdir()} != {"REVISION", "rebuild", "runtime", ".venv"}):
        raise ValueError
    application(release)
    for name in ("runtime", ".venv"):
        if (release / name).is_symlink() or not (release / name).is_dir():
            raise ValueError
    label = release / "REVISION"
    if label.is_symlink() or not label.is_file() or label.read_text().strip() != revision:
        raise ValueError
    tools = ("postgres", "pg_ctl", "pg_controldata", "initdb", "psql")
    for name in [".venv/bin/python", *(f"runtime/pg16/bin/{tool}" for tool in tools)]:
        program = (release / name).resolve(strict=True)
        if not program.is_relative_to(release) or not program.is_file() or not os.access(program, os.X_OK):
            raise ValueError
    return _measure(release, internal_links=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("record", "verify"))
    parser.add_argument("release", type=Path)
    parser.add_argument("revision")
    parser.add_argument("expected", nargs="?")
    args = parser.parse_args(argv)
    try:
        value = bundle(args.release, args.revision)
        if args.command == "record" and args.expected is None:
            print(value)
            return 0
        if args.command == "verify" and args.expected == value:
            print("Verified release")
            return 0
    except (OSError, RuntimeError, ValueError):
        pass
    print("Release verification failed")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
