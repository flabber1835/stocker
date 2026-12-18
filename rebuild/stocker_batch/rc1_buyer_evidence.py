"""One separately sealed cash-buyer lookup for retrospective research only."""

from collections.abc import Callable
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from . import alpaca_paper, figi, postgres, rc1_actions, rc1_evidence, rc1_formation_inputs as inputs
from .paper_price_refresh import publish_bytes
from .planning import PlanningRefused, closing_calendar, session_input


LIMIT = 65536


def _invalid():
    return PlanningRefused("RC1_BUYER_EVIDENCE_INVALID", "Require a private, bound retrospective buyer lookup")


def _scope(root, seal, row, asset):
    markers = ("inputs.sha256", "start.gz", "request.json", "paired.json")
    if any((p / marker).exists() for p in (root, *root.parents) for marker in markers):
        raise _invalid()
    inputs.private(root)
    if not isinstance(row, dict) or not isinstance(asset, figi.Identity):
        raise _invalid()
    event = alpaca_paper.parse_nonzero_uuid(row.get("id"))
    code = row.get("acquirer_cusip")
    target, other = row.get("acquiree_symbol"), row.get("acquiree_cusip")
    try:
        day = session_input(row.get("effective_date"))
        close = closing_calendar(day).session_close(day).to_pydatetime()
    except ValueError:
        raise _invalid() from None
    if (not isinstance(seal, str) or not re.fullmatch("[0-9a-f]{64}", seal)
            or not event or row["id"] != str(event) or row.get("ex_date") not in (None, str(day))
            or not asset.asset_id.int or asset.ticker != row.get("acquirer_symbol")
            or not isinstance(target, str) or not target or target != target.strip()
            or target == asset.ticker or other == code or not rc1_evidence.valid_cusip(other)
            or asset.exchange not in rc1_evidence.VENUES or not rc1_evidence.valid_cusip(code)):
        raise _invalid()
    scope = dict(version="alpaca-retrospective-cash-buyer-1", inputs=seal, effective_date=str(day),
                 event=str(event), action=rc1_actions.fingerprint("cash_mergers", row),
                 asset=asset.model_dump(mode="json"), cusip=code, origin=alpaca_paper.PAPER_ORIGIN,
                 path="/v2/assets/" + code)
    return root / f"cash-buyer-v1-{event}.json", scope, close


def _encode(scope, close, asset, response, received):
    # The exact request path binds the CUSIP even when the asset response omits it.
    if (not rc1_evidence.matches(response, asset, scope["cusip"])
            or "error" in response or "errors" in response):
        raise _invalid()
    try:
        stamp = datetime.fromisoformat(received)
        raw = postgres.canonical_json(dict(scope, received=received, response=response))
    except (TypeError, ValueError):
        raise _invalid() from None
    if (stamp.tzinfo != timezone.utc or stamp.isoformat() != received
            or not close <= stamp <= inputs.now() or len(raw) > LIMIT):
        raise _invalid()
    return raw


def capture(root: Path, seal: str, row: dict, asset: figi.Identity, lookup: Callable[[str], dict]) -> str:
    """Publish once outside the study. Retain the returned digest independently."""
    path, scope, close = _scope(root, seal, row, asset)
    if path.exists() or inputs.now() < close:
        raise _invalid()
    answer = lookup(scope["path"])
    raw = _encode(scope, close, asset, answer, inputs.now().isoformat())
    publish_bytes(path, raw)
    digest = sha256(raw).hexdigest()
    verify(root, seal, row, asset, digest)
    return digest


def verify(root: Path, seal: str, row: dict, asset: figi.Identity, digest: str) -> str:
    """Reconstruct the exact lookup scope offline. Return only the event fingerprint."""
    path, scope, close = _scope(root, seal, row, asset)
    if not path.is_file() or path.stat().st_mode & 0o077 or path.stat().st_size > LIMIT:
        raise _invalid()
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise _invalid()
    try:
        saved = json.loads(raw, object_pairs_hook=postgres.unique_keys)
        expected = _encode(scope, close, asset, saved["response"], saved["received"])
    except (KeyError, TypeError, ValueError):
        raise _invalid() from None
    if raw != expected:
        raise _invalid()
    return scope["action"]
