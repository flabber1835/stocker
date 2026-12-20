"""Private, immutable files used by the local RC1 backup and restore commands."""

from datetime import date
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
import stat
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from deploy import rc1_database, shadow_host
from stocker_batch import postgres, rc1_daily, rc1_rehearsal, rc1_review_evidence

DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
BATCH = re.compile(rf"(?:[0-9a-f]{{64}}|actions-v1-{DAY}-{DAY}-asof-{DAY})\.gz")
REVIEW_HISTORY = re.compile(rf"({DAY})\.([0-9a-f]{{64}})\.unresolved\.json")
SUBDIRS = {"daily", "reviews"}
Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
DIRECTORY = stat.S_IFDIR | 0o700
REGULAR = stat.S_IFREG | 0o600


class File(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    size: Annotated[int, Field(gt=0)]
    sha256: Digest


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal["rc1-local-v1"] = "rc1-local-v1"
    revision: Annotated[str, Field(pattern="^[0-9a-f]{40}$")]
    due: date
    database: rc1_database.Snapshot
    publication: Digest
    captures: dict[str, File]
    formation: Digest | None = Field(default=None, exclude_if=lambda value: value is None)

    def encode(self):
        return postgres.canonical_json(self.model_dump(mode="json"))

    def result(self):
        report = dict(status="verified", due=str(self.due), published=self.database.session,
                      captured=f"daily/{self.due}.json" in self.captures,
                      sha256=sha256(self.encode()).hexdigest())
        if self.formation is not None:
            require(self.database.session == str(self.due) and not report["captured"])
            report["formation_seed"] = True
        return report


def require(ok):
    if not ok:
        raise ValueError("Local backup verification failed")


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fingerprint(path, *, sealed=True):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
            and path.resolve(strict=True) == path)
    if sealed:
        require(info.st_mode == REGULAR)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        require(os.path.samestat(info, os.fstat(f.fileno())))
        return File(size=info.st_size, sha256=file_digest(f, "sha256").hexdigest())


def captures(root, *, sealed):
    """Use a closed set of locations. Never walk a settings or state directory."""
    require(root.resolve(strict=True) == root and root.is_dir())
    result = {}
    active_reviews = set()
    folders = [root]
    for folder in folders:
        if sealed:
            shadow_host.private(folder, DIRECTORY)
        for item in folder.iterdir():
            name = item.name
            require(not item.is_symlink())
            if folder == root:
                if not sealed and name == "dividend-evidence":
                    # External inputs. Retain only evidence used in pinned review files.
                    shadow_host.private(item, DIRECTORY)
                    continue
                if name in SUBDIRS or name == rc1_review_evidence.FOLDER:
                    require(item.is_dir())
                    folders.append(item)
                    continue
                if not sealed and name in {".capture.lock", ".actions.lock"}:
                    require(item.is_file())
                    continue
                if not sealed and name == ".repair-cursor":
                    shadow_host.private(item, REGULAR)
                    require(item.stat().st_nlink == 1 and item.stat().st_size <= 10)
                    continue
                require(BATCH.fullmatch(name))
            else:
                revision = folder.name == "reviews" and REVIEW_HISTORY.fullmatch(name)
                require(revision or re.fullmatch(rf"{DAY}\.json", name))
            evidence = fingerprint(item, sealed=sealed)
            result[item.relative_to(root).as_posix()] = evidence
            if folder.name == rc1_review_evidence.FOLDER and folder != root:
                _, digest = rc1_review_evidence.read(root, date.fromisoformat(item.stem))
                require(evidence.sha256 == digest)
                continue
            if folder != root:
                record = (rc1_daily.Receipt.model_validate_json(item.read_bytes()) if folder.name == "daily"
                          else rc1_rehearsal.read_review(item)[0])
                if revision:
                    require(str(record.session) == revision[1] and evidence.sha256 == revision[2]
                            and record.unresolved)
                    active_reviews.add(f"reviews/{record.session}.json")
                else:
                    require(str(record.session) == item.stem)
    require(active_reviews <= result.keys())
    if sealed:
        require(SUBDIRS <= {folder.name for folder in folders[1:]})
    return result


def copy_file(source, path, original):
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src, path.open("xb") as dst:
        os.fchmod(dst.fileno(), 0o600)
        while chunk := src.read(1024 * 1024):
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    require(fingerprint(path) == original)


def copy_inputs(source, target, expected):
    """Use only enumerated local relative paths, even if manifest bytes were tampered with."""
    actual = captures(source, sealed=False)
    require(actual == expected)
    target.mkdir(mode=0o700, exist_ok=True)
    require(target.resolve(strict=True) == target and not set(target.iterdir()) - {target / "reviews"})
    # Provision creates captures implicitly with parents=True.
    target.chmod(0o700)
    folders = SUBDIRS.copy()
    if (source / rc1_review_evidence.FOLDER).is_dir():
        folders.add(rc1_review_evidence.FOLDER)
    for folder in folders:
        p = target / folder
        p.mkdir(mode=0o700, exist_ok=True)
        shadow_host.private(p, DIRECTORY)
    for name, original in actual.items():
        copy_file(source / name, target / name, original)
    for folder in folders:
        sync(target / folder)
    sync(target)


def seal(directory, manifest):
    with (directory / "manifest.json").open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(manifest.encode())
        f.flush()
        os.fsync(f.fileno())
    sync(directory / "database")
    sync(directory)
    return manifest.result()["sha256"]


def verify(directory: Path, revision: str, expected: str) -> Manifest:
    """Trust the operator's separate digest, never a digest read from this folder."""
    shadow_host.private(directory, DIRECTORY)
    require({p.name for p in directory.iterdir()} == {"manifest.json", "database", "captures"})
    path = directory / "manifest.json"
    require(fingerprint(path).sha256 == expected)
    data = path.read_bytes()
    manifest = Manifest.model_validate_json(data)
    require(sha256(data).hexdigest() == expected and data == manifest.encode() and manifest.revision == revision)
    require(manifest.database.session and date.fromisoformat(manifest.database.session) <= manifest.due)
    require(captures(directory / "captures", sealed=True) == manifest.captures)
    rc1_database.validate(directory / "database", manifest.database.model_dump(mode="json"))
    return manifest
