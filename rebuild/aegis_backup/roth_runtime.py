"""Build the standalone 5.58 recovery candidate. Never install or unpack it here."""

from gzip import GzipFile
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tarfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import rehearsal_image as image


SOURCE = "291b286f8aed2e7df16097e2c12051b44d979d05"
JOURNAL = "rebuild/stocker_batch/aegis_journal.py"
POLICY = "rebuild/stocker_batch/aegis_reviewed.py"
RULE = "rebuild/aegis_capture/rate_rule.py"
SPIN = "rebuild/aegis_capture/spin.py"
SPIN_SOURCE = "rebuild/aegis_backup/pinned/558/spin.py.source"
JOURNAL_SOURCE = "rebuild/aegis_backup/pinned/558/aegis_journal.py.source"
PINS = {
    JOURNAL: "6034709390862273f82c821fa96084f8e3c343e27a63ea13a9ae1f2c681cdd43",
    POLICY: "42d069ace2b874a7c0d0680bff67449735c67ccc9aa46249a66e6526ccb9f3cb",
    RULE: "9558ab6267c4447270993c74e5ab6ef0a6f8beb977427b7089c351c56274b250",
    SPIN: "55bba32ef97965d9b1fe37a98d40e0880fd214e49eae52e7f9ebad59d501ae08",
}
# Independently computed from the authenticated kit and the four pinned Git blobs.
TAR_SHA256 = "95bd6c776413ec3ef2c6049f157ff37e63e3b5a61431e56b6eb8e5d975d434af"
LIMIT = 128 << 20


def _sources():
    root = Path(__file__).resolve().parents[2]
    historical = {SPIN: SPIN_SOURCE, JOURNAL: JOURNAL_SOURCE}
    return {name: image._read(root / historical.get(name, name), 1 << 20, pin)
            for name, pin in PINS.items()}


def _compose(base, output, code):
    """Only called after authenticating all base bytes. Never follow archive links."""
    note = ("Aegis Max Roth offline recovery candidate 5.58\n"
            f"Base SHA256 {image.KIT}\nJournal, reviewed policy, rate and spin rules from {SOURCE}\n")
    additions = {POLICY: code[POLICY], "rebuild/aegis_capture": None,
                 RULE: code[RULE], SPIN: code[SPIN], "ROTH-RECOVERY.txt": note.encode("ascii")}
    _repack(base, output, {JOURNAL: code[JOURNAL]}, additions)


def _repack(base, output, replacements, additions):
    names = set()
    with tarfile.open(fileobj=BytesIO(base), mode="r:gz") as original:
        for member in original:
            name = member.name
            image.check(name not in names and name not in additions)
            names.add(name)
            # The pinned base has only directories, files and internal symbolic links.
            # Preserve their order, link targets and modes. Drop host-specific PAX times.
            if name in replacements:
                image.check(member.isfile())
                image._add(output, name, replacements[name], member.mode)
            else:
                item = tarfile.TarInfo(name)
                item.mode, item.size = member.mode, member.size
                item.type, item.linkname = member.type, member.linkname
                output.addfile(item, original.extractfile(member) if member.isfile() else None)
    image.check(replacements.keys() <= names)
    for name, data in additions.items():
        image._add(output, name, data, 0o755 if data is None else 0o644)


def build(base: Path, target: Path) -> dict:
    """One fresh destination. Verify content before creation and stored bytes after sync."""
    return _write(base, target, _sources, _compose, SOURCE, TAR_SHA256)


def _write(base, target, sources, compose, revision, tar_digest):
    image.check(target.parent.resolve(strict=True) == target.parent and not os.path.lexists(target))
    original = image._read(base, LIMIT, image.KIT)
    code = sources()
    compressed = BytesIO()
    with GzipFile(filename="", fileobj=compressed, mode="wb", mtime=0, compresslevel=6) as stream:
        with tarfile.open(fileobj=stream, mode="w|", format=tarfile.GNU_FORMAT) as archive:
            compose(original, archive, code)
    image.check(0 < compressed.tell() <= LIMIT)
    compressed.seek(0)
    with GzipFile(fileobj=compressed, mode="rb") as stream:
        image.check(file_digest(stream, "sha256").hexdigest() == tar_digest)
    payload = compressed.getvalue()
    digest = sha256(payload).hexdigest()
    with open(target, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
        image.check(handle.write(payload) == len(payload))
        handle.flush()
        os.fsync(handle.fileno())
    image._read(target, LIMIT, digest)
    return dict(source=revision, base=image.KIT, tar_sha256=tar_digest,
                sha256=digest, bytes=len(payload), trading_enabled=False)


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(build(*(Path(arg).absolute() for arg in sys.argv[1:]))))
