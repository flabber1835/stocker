"""Read separately approved dated receipts. No discovery, self-approval or network access."""

import json
import os
from pathlib import Path
import stat

from . import postgres, rc1_dividend_resolution as resolution
from .planning import Contract
from .v3_pending import Digest, invalid


class Approval(Contract):
    received: str
    approval: Digest


def _private(info, directory=False):
    valid = stat.S_ISDIR if directory else stat.S_ISREG
    if (not valid(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid()
            or not directory and info.st_nlink != 1):
        raise invalid()


def _read(fd, name, limit):
    stream = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(stream, "rb") as file:
        _private(os.fstat(stream))
        data = file.read(limit + 1)
        if not 0 < len(data) <= limit:
            raise invalid()
        return data.decode("utf-8")


def _witnesses(root: Path, day, codes):
    if not codes:
        return {}
    if root.resolve() != root:
        raise invalid()
    try:
        folder = os.open(root / "dividend-evidence", os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    except FileNotFoundError:
        return {}
    try:
        _private(os.fstat(folder), directory=True)
        try:
            index = _read(folder, day.isoformat() + ".json", 65536)
        except FileNotFoundError:
            return {}
        entries = json.loads(index, object_pairs_hook=postgres.unique_keys)
        if not isinstance(entries, dict) or not entries or not entries.keys() <= codes:
            raise invalid()
        proofs = {}
        for code, values in entries.items():
            pin = Approval.model_validate(values)
            body = _read(folder, pin.approval + ".json", 4 * 1024 * 1024)
            proofs[code] = resolution.Witness(**pin.model_dump(), body=body)
        return proofs
    finally:
        os.close(folder)


def releases(root, day, rights, seconds):
    try:
        proofs = _witnesses(root, day, {right.notice.cusip for right in rights})
        return resolution.confirmed(rights, proofs, day, seconds)
    except (ValueError, OSError, RecursionError, TypeError):
        raise invalid() from None
