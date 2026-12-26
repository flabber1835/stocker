"""Add only missing Testudo identity facts from a reviewed, dated source."""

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


def supplement(links, registry, predecessor, day, evidence, expected):
    """Require the exact reviewed version. Never change earlier closes."""
    _require(sha256(evidence).hexdigest() == expected)
    review = Review.model_validate(json.loads(evidence, object_pairs_hook=unique_keys))
    _require(review.predecessor == predecessor and review.session == day)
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
        seen.add(key)
        owners[item.cusip] = key
        result[key] = link.model_copy(update=dict(issuer_id=item.issuer_id, cusip=item.cusip,
                                                review=(day, item.reference, expected), near_ranking=False))
    return result
