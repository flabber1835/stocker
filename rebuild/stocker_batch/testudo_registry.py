"""Add only missing Testudo identity facts from a reviewed, dated source."""

from base64 import b64decode, b64encode
from hashlib import sha256
import json

from pydantic import Field

from .figi import Identity
from .json_fields import unique_keys
from .planning import Contract, PlanningRefused, Session
from .ranking import Name
from .testudo_collection import Cusip, Figi
from .v3_pending import Digest

UNKNOWN = "UNRESOLVED:"


class Addition(Contract):
    asset: Identity
    security_id: Name
    figi: tuple[Figi, Figi]
    issuer_id: Name
    cusip: Cusip
    reference: Name


class Review(Contract):
    predecessor: Digest
    session: Session
    additions: tuple[Addition, ...] = Field(min_length=1)


def _require(ok):
    if not ok:
        raise PlanningRefused("TESTUDO_IDENTITY_CONFLICT", "Review the dated security mapping")


def _review(evidence, expected, predecessor, day):
    _require(sha256(evidence).hexdigest() == expected)
    review = Review.model_validate(json.loads(evidence, object_pairs_hook=unique_keys))
    _require(review.predecessor == predecessor and review.session == day)
    return review


def review_bytes(registry, *, expected: str, predecessor: str, day) -> bytes:
    """Read an already reviewed document under independent pins. Never grant approval."""
    matched = {key: link for key, link in registry.items() if link.review and link.review[2] == expected}
    carriers = [key for key, link in matched.items() if link.review_b64 is not None]
    _require(len(carriers) == 1)
    encoded = matched[carriers[0]].review_b64
    _require(sum(link.review_b64 == encoded for link in registry.values()) == 1)
    raw = b64decode(encoded, validate=True)
    _require(b64encode(raw).decode("ascii") == encoded)
    review = _review(raw, expected, predecessor, day)
    _require(carriers[0] == review.additions[0].asset.asset_id)
    for item in review.additions:
        link = matched.pop(item.asset.asset_id, None)
        _require(link and link.asset == item.asset and link.security_id == item.security_id
                 and link.issuer_id == item.issuer_id and link.cusip == item.cusip and link.figi == item.figi
                 and link.review == (day, item.reference, expected))
    _require(not matched)
    return raw


def supplement(links, registry, predecessor, day, evidence, expected):
    """Require the exact reviewed version. Never change earlier closes."""
    review = _review(evidence, expected, predecessor, day)
    result = links.copy()
    owners = {v.cusip: k for k, v in registry.items() if v.cusip}
    seen = set()
    for item in review.additions:
        key = item.asset.asset_id
        link = links.get(key)
        _require(key not in seen and link and item.asset == link.asset and link.security_id == item.security_id
                 and item.figi == link.figi and item.reference.strip() and not item.issuer_id.startswith(UNKNOWN)
                 and link.issuer_id in (UNKNOWN + str(key), item.issuer_id)
                 and link.cusip in (None, item.cusip) and owners.get(item.cusip, key) == key
                 and (not link.cusip or link.issuer_id.startswith(UNKNOWN)))
        proof = (day, item.reference, expected)
        encoded = None if seen else b64encode(evidence).decode("ascii")
        _require(link.review in (None, proof) and link.review_b64 in (None, encoded))
        seen.add(key)
        owners[item.cusip] = key
        result[key] = link.model_copy(update=dict(issuer_id=item.issuer_id, cusip=item.cusip,
                                                review=proof, review_b64=encoded, near_ranking=False))
    return result
