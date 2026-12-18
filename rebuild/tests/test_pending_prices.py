"""Rechecking the pending decision from the evidence available before staging."""

from dataclasses import replace
from datetime import datetime, time, timezone
from decimal import Decimal as D
from unittest.mock import MagicMock

import pytest

from stocker_batch import rc1_actions, rc1_collect, rc1_daily, rc1_pending_prices, v3_feed
from stocker_batch.planning import PlanningRefused
from test_auto_pending import DAY, PREVIOUS, publish as publish


def _database():
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = None
    return db


def _reseal(review, *, seconds=None):
    seal = rc1_daily.automatic_digest(review.reference)
    if seconds is None:
        seconds = int(review.reference.split(":")[1])
    reference = rc1_daily.review_reference(review, seconds, seal, bytes(8))
    return review.model_copy(update={"reference": reference})


@pytest.mark.parametrize("bad", [D("NaN"), D("-1"), D(0), "400", 400.0, True, None])
def test_provider_evidence_requires_finite_positive_decimals(bad):
    with pytest.raises(PlanningRefused):
        rc1_pending_prices.Bar.capture(dict.fromkeys("ohlcv", D(400)) | {"o": bad})


@pytest.mark.parametrize("offset", [-3600 * 8, -1, 86400])
def test_pending_stamp_requires_same_session_after_capture(publish, tmp_path, offset):
    review = publish()
    captured = datetime.combine(DAY, time(22), timezone.utc)
    changed = _reseal(review, seconds=int(captured.timestamp()) + offset)
    with pytest.raises(PlanningRefused):
        rc1_daily.reviewed_day(_database(), tmp_path, DAY, changed)


def test_proof_retains_only_dated_ohlcv_and_exact_price_precision(publish, tmp_path):
    review = publish()
    parsed = v3_feed.DistributionReview.model_validate_json(review.model_dump_json())
    assert parsed.pending_prices.keys() == {"first"}
    before, after = parsed.pending_prices["first"]
    assert before.session == PREVIOUS and after.session == DAY
    assert before.adjusted.c.as_tuple() == D("399.430000").as_tuple()
    assert before.raw.model_dump().keys() == set("ohlcv")
    assert before.raw == after.raw == after.adjusted
    assert rc1_pending_prices.Bar.capture(dict(before.raw.model_dump(), t="ignored", n=10)) == before.raw
    rc1_daily.reviewed_day(_database(), tmp_path, DAY, parsed)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "dates", "precision", "rate", "opening", "volume", "flag"])
def test_recomputed_checksum_cannot_replace_dated_proof(publish, tmp_path, fault):
    review = publish(adjusted="399.600000")
    notice, = review.pending
    assert not notice.confirmed_price
    prices = review.pending_prices.copy()
    a, b = prices["first"]
    if fault == "missing":
        prices.clear()
    elif fault == "duplicate":
        prices["other"] = prices["first"]
    elif fault == "dates":
        prices["first"] = b, a
    elif fault == "precision":
        changed = a.adjusted.model_copy(update={"c": D("399.60")})
        prices["first"] = a.model_copy(update={"adjusted": changed}), b
    elif fault == "rate":
        source, = notice.sources
        altered = source.model_copy(update={"rate": D("0.570")})
        assert source == altered and str(source.rate) != str(altered.rate)
        notice = notice.model_copy(update={"sources": (altered,)})
    elif fault in {"opening", "volume"}:
        raw = a.raw.model_copy(update={"o": D("399"), "l": D("399")} if fault == "opening" else {"v": D(1)})
        prices["first"] = a.model_copy(update={"raw": raw}), b
        # Even the new price digest cannot override a sealed bar.
        proof = [[review.listings["first"].ticker, str(t.session), t.raw.model_dump(), t.adjusted.model_dump()]
                 for t in prices["first"]]
        notice = notice.model_copy(update={"prices": rc1_actions.fingerprint("sip", proof)})
    else:
        notice = notice.model_copy(update={"confirmed_price": True})
    changed = review.model_copy(update={"pending_prices": prices, "pending": (notice,)})
    with pytest.raises(PlanningRefused):
        rc1_daily.reviewed_day(_database(), tmp_path, DAY, _reseal(changed))


def test_restore_requires_both_original_inventory_decisions_and_receipts(publish, tmp_path):
    review = publish()
    db = _database()
    before, after = (rc1_daily.verify_day(db, tmp_path, day) for day in (PREVIOUS, DAY))
    previous, today = (rc1_collect.inventory(db, day)[0] for day in (PREVIOUS, DAY))
    key = review.listings["first"].asset_id
    old = previous.entries[key]
    changed = replace(old, decision=old.decision.model_copy(update={"kind": "GDR"}))
    bad = replace(previous, entries=previous.entries | {key: changed})
    with pytest.raises(PlanningRefused):
        rc1_pending_prices.verify(review, before, after, bad, today)
    rc1_daily.receipt_path(tmp_path, PREVIOUS).write_bytes(b"changed")
    with pytest.raises(PlanningRefused):
        rc1_daily.reviewed_day(db, tmp_path, DAY, review)
