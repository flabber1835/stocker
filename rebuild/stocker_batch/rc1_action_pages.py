"""Separate, opt-in research receipt for one Alpaca action processing window."""

from datetime import date, datetime, timezone
from decimal import InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path

from . import alpaca_data, postgres, rc1_actions, rc1_action_index, rc1_formation_inputs as inputs
from .paper_price_refresh import publish_bytes
from .planning import PlanningRefused


MAX_PAGES = rc1_actions.MAX_PAGES
MAX_BYTES = rc1_actions.MAX_BYTES


def _invalid():
    return PlanningRefused("RC1_ACTION_PAGES_INVALID", "Require the complete original action page sequence")


def _path(root, first, last):
    if type(first) is not date or type(last) is not date or first > last:
        raise _invalid()
    markers = ("inputs.sha256", "start.gz", "request.json", "paired.json", "formation.json", "origin.sha256")
    if any(os.path.lexists(p / marker) for p in (root, *root.parents) for marker in markers):
        raise _invalid()
    inputs.private(root)
    return root / f"action-pages-v1-{first}-{last}.json"


def _encode(data):
    try:
        return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False,
                          default=rc1_actions._encode).encode()
    except (TypeError, ValueError, RecursionError):
        raise _invalid() from None


def _decode(raw):
    try:
        return json.loads(raw, object_pairs_hook=lambda pairs: rc1_actions._decode(postgres.unique_keys(pairs)))
    except (TypeError, ValueError, RecursionError, InvalidOperation):
        raise _invalid() from None


class _Pages:
    """Drive the same paginator from a live request or a finite sequence of saved answers."""

    def __init__(self, *, source=None, saved=()):
        self.source, self.saved = source, saved
        self.pages = []
        self.size = 0
        self.last = None

    def _get_json(self, origin, path, params):
        pos = len(self.pages)
        if origin != alpaca_data.DATA_ORIGIN or path != rc1_actions.PATH or pos >= MAX_PAGES:
            raise _invalid()
        if self.source is not None:
            start = inputs.now()
            payload = self.source._get_json(origin, path, dict(params))
            end = inputs.now()
        else:
            try:
                page = self.saved[pos]
                start = datetime.fromisoformat(page["started"])
                end = datetime.fromisoformat(page["received"])
                payload = page["payload"]
            except (IndexError, KeyError, TypeError, ValueError):
                raise _invalid() from None
        if (not alpaca_data._valid_page(payload) or payload.keys() != {"corporate_actions", "next_page_token"}
                or start.tzinfo != timezone.utc or end.tzinfo != timezone.utc
                or start > end or (self.last is not None and self.last > start)):
            raise _invalid()
        self.last = end

        # Hash the parsed payload, preserving Decimal precision. Never store headers.
        raw = _encode(payload)
        self.size += len(raw) + len(_encode(params))
        if self.size > MAX_BYTES:
            raise _invalid()
        if self.source is not None:
            frozen = _decode(raw)
            if payload != frozen:
                raise _invalid()
            payload = frozen
        self.pages.append(dict(query=dict(params), started=start.isoformat(), received=end.isoformat(),
                               sha256=sha256(raw).hexdigest(), payload=payload))
        return payload


def _receipt(reader, first, last):
    groups = rc1_actions._download(reader, first, last, online=reader.source is not None)
    rc1_action_index.build(groups)
    now = inputs.now()
    if now.tzinfo != timezone.utc or reader.last > now:
        raise _invalid()
    coverage = dict(complete=True, pages=len(reader.pages), rows={k: len(v) for k, v in groups.items()},
                    groups_sha256=rc1_actions.fingerprint("groups", groups))
    raw = _encode(dict(version="alpaca-action-pages-1", policy="research-participants-1",
                       origin=alpaca_data.DATA_ORIGIN, path=rc1_actions.PATH, first=str(first), last=str(last),
                       coverage=coverage, pages=reader.pages))
    if len(raw) > MAX_BYTES:
        raise _invalid()
    return raw, rc1_actions.Capture(first, last, dict(groups))


def collect(root: Path, source, first: date, last: date) -> str:
    """Record one complete window outside the study. Keep the returned digest independently."""
    path = _path(root, first, last)
    if source is None or path.exists():
        raise _invalid()
    raw, _ = _receipt(_Pages(source=source), first, last)
    try:
        publish_bytes(_path(root, first, last), raw)
    except FileExistsError:
        raise _invalid() from None
    return sha256(raw).hexdigest()


def replay(root: Path, first: date, last: date, digest: str) -> rc1_actions.Capture:
    """Reconstruct the exact query chain and canonical bytes with no online fallback."""
    path = _path(root, first, last)
    if not path.is_file() or path.stat().st_mode & 0o077 or path.stat().st_size > MAX_BYTES:
        raise _invalid()
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or sha256(raw).hexdigest() != digest:
        raise _invalid()
    record = _decode(raw)
    if (not isinstance(record, dict) or not isinstance(record.get("pages"), list)
            or not 1 <= len(record["pages"]) <= MAX_PAGES):
        raise _invalid()
    expected, capture = _receipt(_Pages(saved=record["pages"]), first, last)
    if raw != expected:
        raise _invalid()
    return capture
