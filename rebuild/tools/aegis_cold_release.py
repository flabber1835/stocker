"""Rebuild the two pinned, code-only Aegis Max releases from an existing Git store."""

import argparse
import ast
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import zipfile


RELEASES = {
    "daily": ("89f96291043d3a11cd858568509450a4b3c2b7b9",
              "549e9f3edeb1d5c540357b1ef7014c46e0456b8410c010cd64f6801ed5df2c87"),
    "paper": ("d2cd20e6304327e581d575bb52fa47bde2ea1ae8",
              "2e657d527dbb00fd4fde52fe6deaabc2d909aa16a733909719fa834bd938a5e6"),
}
FOLDERS = ("rebuild/deploy", "rebuild/stocker_batch")
MODULE = re.compile(r"rebuild/(?:deploy|stocker_batch)/[A-Za-z0-9_]+\.py")
ROOTS = ("rebuild/deploy/aegis_daily.py", "rebuild/deploy/aegis_timer.py",
         "rebuild/stocker_batch/__init__.py", "rebuild/stocker_batch/aegis_max_execution.py",
         "rebuild/stocker_batch/testudo_roll.py")


def _sources(repo, revision):
    raw = subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(repo), "archive", "--format=tar", revision, *FOLDERS],
        env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0"))
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive:
            if not item.name.endswith(".py"):
                continue
            if not item.isfile() or not MODULE.fullmatch(item.name) or item.name in files:
                raise ValueError("Invalid source member")
            files[item.name] = archive.extractfile(item).read()
    return files


def _daily(files):
    """Reproduce the reviewed import closure without importing any archived code."""
    todo, members = list(ROOTS), {}
    while todo:
        path = todo.pop()
        if path in members:
            continue
        if path not in files:
            raise ValueError("Incomplete daily sources")
        members[path] = files[path]
        for node in ast.walk(ast.parse(files[path], path)):
            if isinstance(node, ast.ImportFrom):
                parent = path.split("/")[1] if node.level else ""
                prefix = ".".join(part for part in (parent, node.module) if part)
                names = [prefix, *(f"{prefix}.{alias.name}" for alias in node.names)]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for name in names:
                module = "rebuild/" + name.replace(".", "/") + ".py"
                if module in files:
                    todo.append(module)
    return members


def _application(files):
    """Mirror deploy.release_digest.application for private Linux files and directories."""
    if not files or not all(MODULE.fullmatch(name) for name in files):
        raise ValueError("Expected Python sources only")
    digest = sha256()
    paths = ["rebuild"]
    for folder in FOLDERS:
        paths.extend([folder, *sorted(k for k in files if k.startswith(folder + "/"))])
    for key in paths:
        mode = stat.S_IFREG | 0o600 if key in files else stat.S_IFDIR | 0o700
        row = [key.removeprefix("rebuild/") if key != "rebuild" else ".", mode,
               sha256(files[key]).hexdigest() if key in files else ""]
        digest.update((json.dumps(row) + "\n").encode("ascii"))
    return digest.hexdigest()


def _package(repo, name):
    revision, expected = RELEASES[name]
    files = _sources(repo, revision)
    if name == "daily":
        files = _daily(files)
    if _application(files) != expected:
        raise ValueError(f"Unverified {name} application")
    files["REVISION"] = (revision + "\n").encode("ascii")
    files["APP_SHA256"] = (expected + "\n").encode("ascii")
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        for key, content in sorted(files.items()):
            info = zipfile.ZipInfo(key)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            out.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED)
    return data.getvalue()


def build(repo: Path, output: Path):
    """Verify both applications before creating a new destination. Never overwrite a release."""
    packages = {name: _package(repo, name) for name in RELEASES}
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {}
    for name, raw in packages.items():
        path = output / f"{name}.zip"
        with path.open("xb") as stream:
            stream.write(raw)
        if path.read_bytes() != raw:
            raise ValueError("Release readback failed")
        revision, app = RELEASES[name]
        report[name] = dict(revision=revision, app=app, archive=sha256(raw).hexdigest(), bytes=len(raw))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.repo, args.output), sort_keys=True))
