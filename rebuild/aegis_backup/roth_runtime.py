"""Build the standalone 5.50 recovery candidate. Never install or unpack it here."""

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


SOURCE = "3d97ed2b5225222482ec4c521e25e9648a5f6dfd"
JOURNAL = "rebuild/stocker_batch/aegis_journal.py"
POLICY = "rebuild/stocker_batch/aegis_reviewed.py"
RULE = "rebuild/aegis_capture/rate_rule.py"
PINS = {
    JOURNAL: "549753dace7341a14b9b2a3f1c2611ea9251de26ea03cff40c51859fa82f4a7b",
    POLICY: "0cdfe5fc01fe70a4720d49107f7e58373a97dd443226be3c14aa6b4e4ee24103",
    RULE: "9558ab6267c4447270993c74e5ab6ef0a6f8beb977427b7089c351c56274b250",
}
# Independently computed from the authenticated kit and the three pinned Git blobs.
TAR_SHA256 = "b3fe0ab0b0a4a9d609983e6845f6c1a6c144885e825940ff0ac4decdc705c290"
LIMIT = 128 << 20


def _sources():
    root = Path(__file__).resolve().parents[2]
    return {name: image._read(root / name, 1 << 20, pin) for name, pin in PINS.items()}


def _compose(base, output, code):
    """Only called after authenticating all base bytes. Never follow archive links."""
    note = ("Aegis Max Roth offline recovery candidate 5.50\n"
            f"Base SHA256 {image.KIT}\nJournal, reviewed policy and rate rule from {SOURCE}\n")
    additions = {POLICY: code[POLICY], "rebuild/aegis_capture": None,
                 RULE: code[RULE], "ROTH-RECOVERY.txt": note.encode("ascii")}
    names = set()
    with tarfile.open(fileobj=BytesIO(base), mode="r:gz") as original:
        for member in original:
            name = member.name
            image.check(name not in names and name not in additions)
            names.add(name)
            # The pinned base has only directories, files and internal symbolic links.
            # Preserve their order, link targets and modes. Drop host-specific PAX times.
            if name == JOURNAL:
                image.check(member.isfile())
                image._add(output, name, code[name], member.mode)
            else:
                item = tarfile.TarInfo(name)
                item.mode, item.size = member.mode, member.size
                item.type, item.linkname = member.type, member.linkname
                output.addfile(item, original.extractfile(member) if member.isfile() else None)
    image.check(JOURNAL in names)
    for name, data in additions.items():
        image._add(output, name, data, 0o755 if data is None else 0o644)


def build(base: Path, target: Path) -> dict:
    """One fresh destination. Verify content before creation and stored bytes after sync."""
    image.check(target.parent.resolve(strict=True) == target.parent and not os.path.lexists(target))
    original = image._read(base, LIMIT, image.KIT)
    code = _sources()
    compressed = BytesIO()
    with GzipFile(filename="", fileobj=compressed, mode="wb", mtime=0, compresslevel=6) as stream:
        with tarfile.open(fileobj=stream, mode="w|", format=tarfile.GNU_FORMAT) as archive:
            _compose(original, archive, code)
    image.check(0 < compressed.tell() <= LIMIT)
    compressed.seek(0)
    with GzipFile(fileobj=compressed, mode="rb") as stream:
        image.check(file_digest(stream, "sha256").hexdigest() == TAR_SHA256)
    payload = compressed.getvalue()
    digest = sha256(payload).hexdigest()
    with open(target, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
        image.check(handle.write(payload) == len(payload))
        handle.flush()
        os.fsync(handle.fileno())
    image._read(target, LIMIT, digest)
    return dict(source=SOURCE, base=image.KIT, tar_sha256=TAR_SHA256,
                sha256=digest, bytes=len(payload), trading_enabled=False)


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(build(*(Path(arg).absolute() for arg in sys.argv[1:]))))
