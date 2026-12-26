"""Original identity review bytes survive an offline journal and backup round trip."""

from base64 import b64encode
from datetime import date
from hashlib import sha256
import json
from uuid import UUID

import pytest

from stocker_batch import testudo_registry as registry, testudo_roll as roll
from stocker_batch.figi import Identity
from stocker_batch.testudo_collection import Link, link_digest


DAY = date(2026, 11, 30)
PRIOR = "a" * 64


def source(number):
    key = UUID(int=number)
    asset = Identity(asset_id=key, ticker=f"T{number}", exchange="NYSE")
    return Link(asset=asset, security_id=str(key), issuer_id=registry.UNKNOWN + str(key),
                figi=(f"{number:012d}", f"{number + 4:012d}"))


def enroll(links, keys, day=DAY, predecessor=PRIOR):
    additions = []
    for key in keys:
        link = links[key]
        additions.append(dict(asset=link.asset.model_dump(mode="json"), security_id=link.security_id,
                              figi=link.figi, issuer_id=f"issuer-{key.int}", cusip=f"{key.int:09d}",
                              reference=f"source-{key.int}"))
    review = dict(predecessor=predecessor, session=day.isoformat(), additions=additions)
    # Keep significant formatting and trailing bytes that re-encoding JSON would lose.
    raw = (json.dumps(review, indent=3) + "\r\n").encode()
    pin = sha256(raw).hexdigest()
    result = registry.supplement(links, links, predecessor, day, raw, pin)
    return result, raw, dict(expected=pin, day=day, predecessor=predecessor)


@pytest.fixture
def reviewed():
    links = {UUID(int=i): source(i) for i in (1, 2, 3)}
    return enroll(links, [UUID(int=2), UUID(int=1)])


def test_exact_document_survives_dormancy_and_independent_reviews(reviewed):
    links, original, pins = reviewed
    first, second = UUID(int=2), UUID(int=1)
    assert links[first].review_b64 == b64encode(original).decode()
    assert links[second].review_b64 is None
    assert links[first].review[2] == links[second].review[2] == pins["expected"]
    links, other, later = enroll(links, [UUID(int=3)], date(2026, 12, 1), "b" * 64)
    dormant = roll._update(None, {}, links)
    encoded = roll._LINKS.dump_json(dormant)
    assert encoded.count(b64encode(original)) == 1 and encoded.count(b64encode(other)) == 1
    restored = roll._LINKS.validate_json(encoded)
    assert registry.review_bytes(restored, **pins) == original
    assert registry.review_bytes(restored, **later) == other
    assert roll._LINKS.dump_json(restored) == encoded


@pytest.mark.parametrize("change", [
    dict(day=date(2026, 12, 1)), dict(predecessor="c" * 64), dict(expected="d" * 64),
])
def test_requires_independent_pins(reviewed, change):
    links, _, pins = reviewed
    with pytest.raises(ValueError):
        registry.review_bytes(links, **(pins | change))


def test_legacy_digest_is_readable_but_missing_bytes_cannot_be_recreated(reviewed):
    links, _, pins = reviewed
    old = {key: link.model_copy(update={"review_b64": None}) for key, link in links.items()}
    encoded = roll._LINKS.dump_json(old)
    assert b"review_b64" not in encoded
    assert roll._LINKS.dump_json(roll._LINKS.validate_json(encoded)) == encoded
    assert link_digest(old) != link_digest(links)
    with pytest.raises(ValueError):
        registry.review_bytes(old, **pins)


def test_missing_member_wrong_owner_and_changed_bytes_are_rejected(reviewed):
    links, raw, pins = reviewed
    first, second = UUID(int=2), UUID(int=1)
    duplicated = links | {second: links[second].model_copy(update={"review_b64": links[first].review_b64})}
    extra = UUID(int=3)
    orphan = links | {extra: links[extra].model_copy(update={"review_b64": links[first].review_b64})}
    moved = duplicated | {first: links[first].model_copy(update={"review_b64": None})}
    changed = links | {first: links[first].model_copy(update={"review_b64": b64encode(raw + b" ").decode()})}
    for invalid in (duplicated, orphan, moved, changed, {first: links[first]}):
        with pytest.raises(ValueError):
            registry.review_bytes(invalid, **pins)


@pytest.mark.parametrize("field,value", [
    ("issuer_id", "different"), ("security_id", "other"), ("cusip", "000000099"),
    ("figi", ("X" * 12, "Y" * 12)), ("review", None),
])
def test_revalidate_each_noncarrier_fact(reviewed, field, value):
    links, _, pins = reviewed
    key = UUID(int=1)
    altered = links | {key: links[key].model_copy(update={field: value})}
    with pytest.raises(ValueError):
        registry.review_bytes(altered, **pins)
