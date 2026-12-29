"""Optional issuer evidence carried by the reviewed release. No runtime source lookups."""

from datetime import date
from hashlib import sha256
from zoneinfo import ZoneInfo

from pydantic import Field

from . import figi, rc1_issuer_reference
from .planning import Contract, PlanningRefused, Session
from .postgres import canonical_json
from .rc1_issuer_filings import CIK, Digest

# Each authorized session binds a separately reviewed SHA-256 and exact canonical Review bytes.
PINNED: tuple[tuple[date, str, bytes], ...] = ()
_NY = ZoneInfo("America/New_York")


class Addition(Contract):
    asset: figi.Identity
    decision: figi.Decision
    cik: CIK


class Review(Contract):
    session: Session
    observation: Digest
    reference: rc1_issuer_reference.Snapshot
    additions: tuple[Addition, ...] = Field(min_length=1)


def _require(valid):
    if not valid:
        raise PlanningRefused("AEGIS_ISSUER_CONFLICT", "Verify the pinned listing and dated SEC evidence")


def _automatic(observation, eligible, assets, reference):
    cutoff = observation.receipt.captured_at
    day = observation.receipt.session
    observed = reference.observed.astimezone(_NY).date()
    _require(cutoff.astimezone(_NY).date() == day and reference.valid_at(cutoff))
    result = assets.copy()
    for key, item in eligible.items():
        row = result[key]
        if row["issuer"] != "UNRESOLVED:" + key or not item.since or item.since > observed:
            continue
        _require(str(item.asset.asset_id) == key == row["sid"] and item.observed <= day
                 and row["ticker"] == item.asset.ticker and "issuer_evidence" not in row
                 and row["figi"] == [item.decision.composite, item.decision.share_class])
        try:
            cik = reference.resolve(item.asset, item.decision, cutoff)
        except PlanningRefused as exc:
            if exc.reason != "RC1_ISSUER_UNRESOLVED":
                raise
            continue
        result[key] = dict(row, issuer=f"SEC_CIK:{int(cik.removeprefix('SEC_CIK:'))}",
                           issuer_evidence=reference.digest)
    return result


def supplement(observation, eligible, assets, *, reference=None):
    """Return a new mapping only for the reviewed native close. Keep prior checkpoints unchanged."""
    day = observation.receipt.session
    matching = [(digest, raw) for session, digest, raw in PINNED if session == day]
    if reference is not None:
        _require(not matching)
        return _automatic(observation, eligible, assets, reference)
    if not matching:
        return assets
    _require(len(matching) == 1)
    (digest, raw), = matching
    _require(sha256(raw).hexdigest() == digest)
    review = Review.model_validate_json(raw)
    _require(canonical_json(review.model_dump(mode="json")) == raw
             and review.session == day and review.observation == observation.digest)
    cutoff = observation.receipt.captured_at
    observed = review.reference.observed.astimezone(_NY).date()
    _require(cutoff.astimezone(_NY).date() == day)
    result = assets.copy()
    for item in review.additions:
        key = str(item.asset.asset_id)
        entry = eligible.get(key)
        row = result.get(key)
        _require(entry and entry.asset == item.asset and entry.decision == item.decision
                 and entry.since and entry.since <= observed <= day and entry.observed <= day
                 and row and row["sid"] == key and row["issuer"] == "UNRESOLVED:" + key
                 and "issuer_evidence" not in row and row["ticker"] == item.asset.ticker
                 and row["figi"] == [item.decision.composite, item.decision.share_class])
        resolved = review.reference.resolve(item.asset, item.decision, cutoff)
        _require(resolved == "SEC_CIK:" + item.cik)
        result[key] = dict(row, issuer=f"SEC_CIK:{int(item.cik)}", issuer_evidence=digest)
    return result
