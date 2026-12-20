"""Check the last scheduled backup independently of collection and trading."""

from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import tempfile

from deploy import rc1_files, shadow_host


MARKER = "last-backup.sha256"


def record(state, digest=None):
    try:
        _write(state, digest)
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _write(state, digest):
    """A failed or interrupted attempt must not look like a successful one."""
    if digest is not None:
        shadow_host.require(re.fullmatch("[0-9a-f]{64}", digest))
    target = state / MARKER
    if os.path.lexists(target):
        shadow_host.private(target, stat.S_IFREG | 0o600)
    with tempfile.NamedTemporaryFile(dir=state, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write((digest or "").encode("ascii"))
            out.flush()
            os.fsync(out.fileno())
            os.replace(temp, target)
            rc1_files.sync(state)
        finally:
            temp.unlink(missing_ok=True)


def current(state, revision, account, day, *, bounded=False):
    """An unverified or absent marker requests work, never a restore."""
    try:
        marker = state / MARKER
        shadow_host.private(marker, rc1_files.REGULAR)
        if marker.stat().st_size != 64:
            return False
        digest = marker.read_text(encoding="ascii")
        if not re.fullmatch("[0-9a-f]{64}", digest):
            return False
        folder = state / "backups"
        generation = folder / f"{day}-{digest}"
        for path in folder, generation:
            shadow_host.private(path, rc1_files.DIRECTORY)
        manifest = generation / "manifest.json"
        shadow_host.private(manifest, rc1_files.REGULAR)
        if bounded and manifest.stat().st_size > 32 * 1024**2:
            return False
        raw = manifest.read_bytes()
        if sha256(raw).hexdigest() != digest:
            return False
        header = rc1_files.Manifest.model_validate_json(raw)
        name = f"daily/{day}.json"
        if (header.revision != revision or header.database.account != account
                or header.database.session != str(day) or header.due != day):
            return False
        receipt = generation / "captures" / name
        if header.formation is not None:
            return name not in header.captures and not os.path.lexists(receipt)
        return (name in header.captures and (not bounded or receipt.lstat().st_size <= 1024)
                and rc1_files.fingerprint(receipt) == header.captures[name])
    except (OSError, ValueError, RuntimeError):
        return False
