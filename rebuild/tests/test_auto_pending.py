"""Use actual daily captures and publication with synthetic listings, prices and cash rows."""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal as D
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest

from stocker_batch import figi, figi_cache, rc1_actions, rc1_auto_review as auto, rc1_daily, rc1_rehearsal
from stocker_batch.alpaca_data import DATA_ORIGIN, PAPER_ORIGIN
from stocker_batch.planning import PlanningRefused
from stocker_batch.wealth_v3 import Book
from test_figi import asset
from test_rc1_auto_review import _bar
from test_v3_feed import CASH, DAY, feed, listing


PREVIOUS = DAY - timedelta(days=1)
FOREIGN = dict(CASH, cusip="000000018", record_date=str(DAY), foreign=True)
OTHER = dict(CASH, symbol="XZ", cusip="000000026", id=str(UUID(int=12)))


@pytest.fixture
def publish(tmp_path, monkeypatch):
    db = MagicMock()
    db.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(auto.sentinel_checkpoints, "lock_offline", Mock())
    monkeypatch.setattr(auto.rc1_restart, "_verified", Mock(return_value=(PREVIOUS, (), auto.rc1_restart._Versions())))
    source = feed()
    monkeypatch.setattr(rc1_daily, "MarketData", lambda: source)
    catalogs, records, directory = {}, {}, {}
    monkeypatch.setattr(figi_cache, "read", lambda db, day: catalogs[day])

    def inputs(db, root, previous, day, now, saved=None):
        assert saved is None
        lots = [dict(security_id=sid, issuer_id=row.issuer_id, slot=i, shares=1, entry_signal=400)
                for i, (sid, row) in enumerate(directory.items())]
        book = Book(session=previous, holdings=lots, initialized=True, formation_started=True, cash=0,
                    pending=rights, version="stocker.wealth-core-v3/2" if rights else "stocker.wealth-core-v3/1")
        plan = dict(shadow_book=book.model_dump(mode="json"),
                    action_tickers={sid: row.ticker for sid, row in directory.items()})
        scope = plan, False, catalogs[previous], catalogs[day], directory
        before = rc1_daily.verify_day(db, root, previous)
        after, seal = rc1_daily.verified_receipt(db, root, day, now=now)
        return scope, before, after, "0" * 64, seal

    monkeypatch.setattr(auto, "_inputs", inputs)

    rights = ()

    def run(rows=(FOREIGN,), *, kind="ADR", prior=None, independent=None, pending=(),
            adjusted="399.430000", broken=None, extra=None, truncated=False, stale=False, later_volume=None):
        nonlocal rights
        rights = pending
        entries = {}
        for index, (name, terms, category) in enumerate(
                (("first", FOREIGN, kind), ("other", OTHER, "Common Stock")), 1):
            ticker, code = terms["symbol"], terms["cusip"]
            record = asset(ticker, index)
            records["/v2/assets/" + code] = dict(record, status="inactive") if stale and index == 1 else record
            item, = figi.inventory([record])
            decision = figi.Decision(status="eligible", kind=category, broad=figi.TYPES[category],
                                     composite=f"BBG{index:09d}", share_class=f"BBG{index + 2:09d}")
            entries[item.asset_id] = figi_cache.Entry(item, PREVIOUS, decision, PREVIOUS)
            directory[name] = listing(PREVIOUS, asset_id=item.asset_id, ticker=ticker, cusip=code, issuer_id=name)

        def respond(origin, path, params):
            if origin == PAPER_ORIGIN:
                return records[path]
            assert origin == DATA_ORIGIN and path == rc1_actions.PATH
            cash = [r for r in active if params["start"] <= r["process_date"] <= params["end"]]
            groups = {"cash_dividends": cash}
            if extra and cash:
                groups.update(extra)
            token = "incomplete" if truncated and "symbols" in params else None
            return dict(corporate_actions=groups, next_page_token=token)

        def bars(symbols, days, adjustment, close):
            prices = {ticker: {d: _bar(400) for d in days} for ticker in symbols}
            if adjustment == "dividend":
                prices["XY"][PREVIOUS] = _bar(adjusted)
                if any(r["symbol"] == "XZ" and r["ex_date"] == str(DAY) for r in rows):
                    prices["XZ"][PREVIOUS] = _bar("399.430000")
                if broken:
                    broken(prices)
            if later_volume and set(days) == {PREVIOUS, DAY} and "XY" in prices:
                for series in prices.values():
                    for bar in series.values():
                        bar["v"] = later_volume
            return prices

        source._get_json.side_effect = respond
        source.historical_rows = Mock(side_effect=bars)
        for day in PREVIOUS, DAY:
            active = prior if day == PREVIOUS and prior is not None else rows
            catalogs[day] = figi_cache.Catalog(day, entries)
            stamp = datetime.combine(day, time(22), timezone.utc)
            rc1_daily.capture_day(db, tmp_path, day, stamp, clock=lambda: stamp)
        active = rows if independent is None else independent
        assert auto.publish(db, tmp_path, DAY, UUID(int=20), clock=lambda: stamp,
                            source_factory=lambda: source) == "published"
        review, _ = rc1_rehearsal.read_review(tmp_path / "reviews" / f"{DAY}.json")
        rc1_daily.reviewed_day(db, tmp_path, DAY, review)
        return review

    return run


def test_later_volume_preserved_on_pending_recheck_and_ordinary_cash(publish):
    review = publish([FOREIGN, OTHER], later_volume=D(1000050))
    assert review.ordinary["other"].per_share == OTHER["rate"]
    assert review.pending[0].confirmed_price and not review.releases
    assert all(p.raw.v == p.adjusted.v == D(1000050) for p in review.pending_prices["first"])


@pytest.mark.parametrize("kind", ["ADR", "NY Reg Shrs", "GDR"])
def test_pending_does_not_absorb_another_ordinary_payment(publish, kind):
    review = publish([FOREIGN, OTHER], kind=kind)
    assert set(review.ordinary) == {"other"} and review.ordinary["other"].per_share == OTHER["rate"]
    notice, = review.pending
    assert notice.security_id == "first" and notice.ex == DAY and notice.confirmed_price
    source, = notice.sources
    assert source.fingerprint == rc1_actions.fingerprint("cash_dividends", FOREIGN)
    assert not review.releases


@pytest.mark.parametrize("additional", [(), (True,), (False,)])
def test_uncertain_amount_keeps_all_sources_and_credits_nothing(publish, additional):
    rows = [FOREIGN] + [dict(FOREIGN, id=str(UUID(int=4)), foreign=flag) for flag in additional]
    review = publish(rows, adjusted="399.600000")
    notice, = review.pending
    assert not notice.confirmed_price and not review.ordinary and not review.releases
    assert [s.provider_id for s in notice.sources] == sorted(UUID(r["id"]) for r in rows)


@pytest.mark.parametrize("changes", [
    dict(foreign=False), dict(record_date=None), dict(record_date=str(PREVIOUS)),
    dict(special=True), dict(currency="CAD"), dict(due_bill_on_date=str(DAY)), dict(cusip=OTHER["cusip"]),
])
def test_bad_terms_never_become_pending(publish, changes):
    with pytest.raises(PlanningRefused):
        publish([FOREIGN | changes])


def test_foreign_flag_alone_is_not_a_depositary_classification(publish):
    with pytest.raises(PlanningRefused):
        publish(kind="Common Stock")


def test_ordinary_review_preserves_the_original_format(publish):
    review = publish([dict(FOREIGN, foreign=False)], kind="Common Stock")
    assert review.ordinary["first"].per_share == FOREIGN["rate"]
    assert {"pending", "releases"}.isdisjoint(review.model_dump(mode="json"))


@pytest.mark.parametrize("changes", [
    dict(extra=dict(stock_dividends=[dict(FOREIGN, id=str(UUID(int=10)))])),
    dict(truncated=True), dict(stale=True),
])
def test_pending_requires_complete_consistent_cash_only_evidence(publish, changes):
    with pytest.raises(PlanningRefused):
        publish(**changes)


@pytest.mark.parametrize("broken", [
    lambda bars: bars["XY"].pop(DAY),
    lambda bars: bars["XY"].pop(PREVIOUS),
    lambda bars: bars["XY"][DAY].update(v=D(12)),
    lambda bars: bars["XY"][PREVIOUS].update(h=D(401)),
    lambda bars: bars["XZ"].update({PREVIOUS: _bar("399.600000")}),
])
def test_pending_cannot_excuse_incomplete_inconsistent_or_unrelated_prices(publish, broken):
    with pytest.raises(PlanningRefused):
        publish(broken=broken)


@pytest.mark.parametrize("changes", [
    dict(independent=[]),
    dict(independent=[dict(FOREIGN, rate=D("0.58"))]),
    dict(prior=[FOREIGN, dict(FOREIGN, id=str(UUID(int=11)))]),
    dict(prior=[FOREIGN, dict(OTHER, ex_date=str(PREVIOUS))]),
])
def test_missing_or_changed_independent_and_prior_evidence_blocks(publish, changes):
    with pytest.raises(PlanningRefused):
        publish(**changes)


def test_second_ordinary_payment_still_requires_gross_price_confirmation(publish):
    with pytest.raises(PlanningRefused):
        publish([FOREIGN, dict(OTHER, rate=D("0.60"))])
