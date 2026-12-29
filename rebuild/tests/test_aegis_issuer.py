"""Exercise the release-pinned issuer path using synthetic SEC and listing evidence."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID

import pytest

from stocker_batch import aegis_issuer as issuer, aegis_notices, aegis_panel, figi, figi_cache
from stocker_batch.postgres import canonical_json
from stocker_batch.rc1_issuer_reference import Snapshot
from test_aegis_books import DAY, KEY, PRIOR, capture, frame

CIK = "0000000018"
OBS = "a" * 64
CLOSE = datetime(2026, 12, 28, 22, tzinfo=timezone.utc)


def sample():
    state, obs = frame(owned=False)
    state["assets"].clear()
    obs.digest = OBS
    obs.receipt.captured_at = CLOSE
    listing = figi.Identity(asset_id=KEY, ticker="T0", exchange="NYSE")
    classification = figi.Decision(status="eligible", composite="BBG012345678", share_class="BBG012345679",
                                    kind="Common Stock", broad="Common Stock")
    obs.eligible[KEY] = figi_cache.Entry(listing, PRIOR, classification, PRIOR)
    return state, obs


def test_native_resolution_requires_unambiguous_current_evidence():
    state, obs = sample()
    ref = Snapshot(observed=CLOSE, source_sha256="b" * 64, adr_sha256=None,
                   rows=(("T0", "NYSE", CIK),), anchors=(("T0", CIK),))
    evidence = aegis_panel.roll(state, obs, capture(), reference=ref).assets[str(KEY)]
    assert evidence["issuer"] == "SEC_CIK:18" and evidence["issuer_evidence"] == ref.digest
    changed = ref.model_copy(update=dict(observed=CLOSE + timedelta(seconds=1)))
    with pytest.raises(issuer.PlanningRefused):
        aegis_panel.roll(state, obs, capture(), reference=changed)
    ref = Snapshot(observed=CLOSE, source_sha256="b" * 64, adr_sha256=None,
                   rows=(("T0", "NYSE", CIK),), anchors=(("T0", None),))
    unknown = aegis_panel.roll(state, obs, capture(), reference=ref).assets[str(KEY)]
    assert unknown["issuer"].startswith("UNRESOLVED:")


def pin(monkeypatch, obs, *, when=CLOSE, observation=OBS, day=DAY, effective=DAY, cik=CIK,
        digest=None, duplicate=False, ambiguous=False):
    item = obs.eligible[KEY]
    reference = Snapshot(observed=when, source_sha256="b" * 64, adr_sha256=None,
                         rows=(("T0", "NYSE", CIK),), anchors=(("T0", None if ambiguous else CIK),))
    addition = issuer.Addition(asset=item.asset, decision=item.decision, cik=cik)
    review = issuer.Review(session=str(effective), observation=observation, reference=reference,
                           additions=(addition,) * (2 if duplicate else 1))
    data = canonical_json(review.model_dump(mode="json"))
    expected = digest or sha256(data).hexdigest()
    monkeypatch.setattr(issuer, "PINNED", ((day, expected, data),))
    return expected


@pytest.mark.parametrize("when", [CLOSE, CLOSE - timedelta(days=4)])
def test_only_reviewed_issuer_is_added_and_registration_survives_a_gap(monkeypatch, when):
    state, obs = sample()
    assert not issuer.PINNED
    unknown = aegis_panel.roll(state, obs, capture()).assets[str(KEY)]
    assert unknown["issuer"] == "UNRESOLVED:" + str(KEY)
    digest = pin(monkeypatch, obs, when=when)
    result = aegis_panel.roll(state, obs, capture())
    row = result.assets[str(KEY)]
    assert row == dict(unknown, issuer="SEC_CIK:18", issuer_evidence=digest)
    assert not row.get("cusip") and not state["assets"]
    saved = aegis_notices.dormant({"assets": result.assets}, {})
    returned = aegis_panel._new(str(KEY), obs.eligible[KEY], saved[str(KEY)])
    assert returned["issuer_evidence"] == digest and returned["issuer"] == "SEC_CIK:18"
    assert returned["closes"] == [None] * 254


def test_reviewed_during_warmup_preserves_prices_and_refuses_a_second_assignment(monkeypatch):
    state, obs = sample()
    key = str(KEY)
    waiting = aegis_panel._new(key, obs.eligible[KEY])
    waiting["closes"][-10:] = [42.] * 10
    state["assets"][key] = waiting
    pin(monkeypatch, obs)
    enriched = aegis_panel.roll(state, obs, capture()).assets[key]
    assert enriched["closes"][-11:] == [42.] * 10 + [50.]
    assert waiting["issuer"] == "UNRESOLVED:" + key
    state["assets"][key] = enriched
    with pytest.raises(ValueError):
        aegis_panel.roll(state, obs, capture())


def test_later_release_evidence_cannot_resolve_an_earlier_session(monkeypatch):
    state, obs = sample()
    pin(monkeypatch, obs, day=DAY + timedelta(days=1))
    row = aegis_panel.roll(state, obs, capture()).assets[str(KEY)]
    assert row["issuer"] == "UNRESOLVED:" + str(KEY)


@pytest.mark.parametrize("invalid", [dict(cik="0000000019"), dict(when=CLOSE + timedelta(seconds=1)),
                                     dict(when=CLOSE - timedelta(days=5)), dict(ambiguous=True),
                                     dict(observation="c" * 64), dict(digest="d" * 64),
                                     dict(effective=PRIOR), dict(duplicate=True)])
def test_conflicting_or_untimely_issuer_evidence_stops_the_close(monkeypatch, invalid):
    state, obs = sample()
    pin(monkeypatch, obs, **invalid)
    with pytest.raises(ValueError):
        aegis_panel.roll(state, obs, capture())
    assert state["assets"] == {}


@pytest.mark.parametrize("field,value", [("ticker", "NEW"), ("exchange", "NASDAQ"),
                                         ("asset_id", UUID(int=444)), ("composite", "BBG012345600"),
                                         ("share_class", "BBG012345611"), ("kind", "REIT")])
def test_exact_native_listing_required(monkeypatch, field, value):
    state, obs = sample()
    pin(monkeypatch, obs)
    entry = obs.eligible.pop(KEY)
    side = "asset" if field in {"ticker", "exchange", "asset_id"} else "decision"
    item = getattr(entry, side).model_copy(update={field: value})
    new = replace(entry, **{side: item})
    obs.eligible[new.asset.asset_id] = new
    with pytest.raises(ValueError):
        aegis_panel.roll(state, obs, capture())
