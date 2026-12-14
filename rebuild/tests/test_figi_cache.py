from datetime import date, timedelta
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import figi, figi_cache
from stocker_batch.planning import PlanningRefused
from test_figi import BRK, ROW, asset
from test_v3_history import initialize

DAY = date(2026, 12, 14)
NEXT = DAY + timedelta(days=1)
YES = figi.decide(BRK, {"data": [ROW]})
NO = figi.decide(BRK, {"data": [dict(ROW, securityType="ETP")]})
UNKNOWN = figi.Decision(status="unresolved")


@pytest.fixture
def journal(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        figi_cache.initialize(db)
    return disposable_database


def refresh(journal, day, assets, mapper):
    return figi_cache.refresh(journal, day, assets, mapper, today=lambda: day)


def test_restart_requests_only_the_failed_batch_and_never_rewrites_history(journal):
    assets = Mock(return_value=[asset("A"), asset("B", 2), asset("C", 3)])
    mapper = Mock(batch_size=2)
    mapper.lookup.side_effect = [(YES, NO), figi.unavailable(), (UNKNOWN,), (YES,)]
    with pytest.raises(PlanningRefused):
        refresh(journal, DAY, assets, mapper)
    with psycopg.connect(journal, autocommit=True) as db:
        incomplete = figi_cache.read(db, DAY)
        assert [x.ticker for x in incomplete.missing] == ["C"]
    first = refresh(journal, DAY, assets, mapper)
    assert not first.missing
    assert first == refresh(journal, DAY, assets, mapper)
    assets.assert_called_once()
    assets.return_value = [dict(r, name="New name", tradable=True) for r in assets.return_value]
    second = refresh(journal, NEXT, assets, mapper)
    assert second.entries[UUID(int=1)] == first.entries[UUID(int=1)]
    assert second.entries[UUID(int=2)] == first.entries[UUID(int=2)]
    assert second.entries[UUID(int=3)].observed == NEXT
    assert [[v.ticker for v in c.args[0]] for c in mapper.lookup.call_args_list] == [
        ["A", "B"], ["C"], ["C"], ["C"]]
    mapper.lookup.side_effect = AssertionError("offline")
    assert refresh(journal, NEXT + timedelta(days=1), assets, mapper).entries == second.entries
    assets.side_effect = AssertionError("offline")
    assert figi_cache.refresh(journal, DAY, assets, mapper, today=lambda: NEXT) == first


def test_changed_identity_and_relisting_invalidate_only_affected_answers(journal):
    assets = Mock(side_effect=[[asset("A"), asset("B", 2), asset("C", 3), asset("D", 4)],
                               [asset("AA"), asset("B", 2, exchange="NASDAQ"), asset("C", 5)],
                               [asset("AA"), asset("B", 2, exchange="NASDAQ"), asset("C", 5), asset("D", 4)]])
    mapper = Mock(batch_size=10)
    mapper.lookup.side_effect = [(YES,) * 4, (NO,) * 3, (NO,)]
    refresh(journal, DAY, assets, mapper)
    changed = refresh(journal, NEXT, assets, mapper)
    assert all(x.decision == NO and x.observed == NEXT for x in changed.entries.values())
    again = refresh(journal, NEXT + timedelta(days=1), assets, mapper)
    assert again.entries[UUID(int=4)].decision == NO
    assert [x.ticker for x in mapper.lookup.call_args.args[0]] == ["D"]


def test_never_backdate_a_lookup_or_save_an_incomplete_batch(journal):
    fetch = Mock(return_value=[asset("A"), asset("B", 2)])
    mapper = Mock(batch_size=2)
    with pytest.raises(PlanningRefused):
        figi_cache.refresh(journal, DAY, fetch, mapper, today=lambda: NEXT)
    fetch.assert_not_called()
    mapper.lookup.return_value = (YES,)
    with pytest.raises(PlanningRefused):
        refresh(journal, DAY, fetch, mapper)
    with psycopg.connect(journal, autocommit=True) as db:
        assert len(figi_cache.read(db, DAY).missing) == 2
    mapper.lookup.return_value = (YES, YES)
    with pytest.raises(PlanningRefused):
        figi_cache.refresh(journal, DAY, fetch, mapper, today=Mock(side_effect=[DAY, NEXT]))
    with pytest.raises(PlanningRefused):
        figi_cache.refresh(journal, DAY, fetch, mapper, today=lambda: NEXT)
    assert refresh(journal, DAY, fetch, mapper).entries[UUID(int=2)].decision == YES


def test_busy_writer_and_midnight_inventory_never_publish_or_repeat_a_lookup(journal):
    assets = Mock(return_value=[asset()])
    mapper = Mock(batch_size=10)
    with psycopg.connect(journal, autocommit=True) as db:
        db.execute("SELECT pg_advisory_lock(%s)", (figi_cache.LOCK,))
        with pytest.raises(PlanningRefused, match="already running"):
            refresh(journal, DAY, assets, mapper)
        assets.assert_not_called()
    with pytest.raises(PlanningRefused, match="crossed"):
        figi_cache.refresh(journal, DAY, assets, mapper, today=Mock(side_effect=[DAY, NEXT]))
    with psycopg.connect(journal, autocommit=True) as db:
        assert figi_cache.read(db, DAY) is None
    mapper.lookup.assert_not_called()


def test_new_policy_does_not_reuse_prior_decisions(journal, monkeypatch):
    assets = Mock(return_value=[asset()])
    mapper = Mock(batch_size=10)
    mapper.lookup.side_effect = [(YES,), (NO,)]
    refresh(journal, DAY, assets, mapper)
    monkeypatch.setattr(figi, "POLICY", "next")
    assert refresh(journal, NEXT, assets, mapper).entries[BRK.asset_id].decision == NO


def test_warrant_is_cached_while_missing_mappings_are_retried(journal):
    assets = Mock(return_value=[asset("XYZW"), asset("ZZZ", 2)])
    warrant = dict(ROW, ticker="XYZW", securityType="Equity WRT", securityType2="Warrant",
                   shareClassFIGI=None)

    def lookup(batch):
        return tuple(figi.decide(item, {"data": [warrant]} if item.ticker == "XYZW"
                                 else {"warning": "No identifier found."}) for item in batch)

    mapper = Mock(batch_size=10)
    mapper.lookup.side_effect = lookup
    refresh(journal, DAY, assets, mapper)
    following = refresh(journal, NEXT, assets, mapper)
    assert [item.ticker for item in mapper.lookup.call_args.args[0]] == ["ZZZ"]
    assert following.entries[UUID(int=1)].observed == DAY
    assert following.entries[UUID(int=1)].decision.status == "excluded"
    assert following.entries[UUID(int=2)].decision.status == "unresolved"


def test_price_continuity_is_independent_of_fresh_mapping_and_exchange_closures(journal):
    fetch = Mock(return_value=[asset()])
    mapper = Mock(batch_size=10)
    mapper.lookup.side_effect = [(UNKNOWN,), (YES,)]
    friday = date(2026, 12, 18)
    monday = date(2026, 12, 21)
    key = BRK.asset_id
    refresh(journal, friday, fetch, mapper)
    current = refresh(journal, monday, fetch, mapper)
    assert current.entries[key].since == friday
    assert current.entries[key].observed == monday
    # Missing Tuesday breaks price continuity even though the classification can be reused.
    wednesday = date(2026, 12, 23)
    after = refresh(journal, wednesday, fetch, mapper)
    assert after.entries[key].since == wednesday
    assert after.entries[key].observed == monday
    refresh(journal, date(2026, 12, 24), fetch, mapper)
    after_holiday = refresh(journal, date(2026, 12, 28), fetch, mapper)
    assert after_holiday.entries[key].since == wednesday
    assert mapper.lookup.call_count == 2
    assert refresh(journal, monday, fetch, mapper) == current


def test_ticker_reuse_and_rename_never_inherit_earlier_bars(journal):
    from stocker_batch.rc1_universe import Observation, observed_series

    fetch = Mock(side_effect=[[asset("ONE"), asset("TWO", 2)], [asset("TWO"), asset("ONE", 3)]])
    mapper = Mock(batch_size=10)
    mapper.lookup.return_value = (YES, YES)
    first = refresh(journal, DAY, fetch, mapper)
    second = refresh(journal, NEXT, fetch, mapper)
    bars = tuple(Observation(session=str(day), raw_close="5", signal_close=5., volume=100.)
                 for day in (DAY, NEXT))
    for entry in second.entries.values():
        series = observed_series(second, entry.asset, bars)
        assert series.valid_from == NEXT
        assert series.bars == (None, bars[-1])
    with pytest.raises(PlanningRefused):
        observed_series(second, first.entries[BRK.asset_id].asset, bars)
    with pytest.raises(PlanningRefused):
        observed_series(first, first.entries[BRK.asset_id].asset, bars)


def test_pre_existing_catalog_cannot_backfill_from_an_older_classification(journal):
    fetch = Mock(return_value=[asset()])
    mapper = Mock(batch_size=10)
    mapper.lookup.return_value = (YES,)
    refresh(journal, DAY, fetch, mapper)
    refresh(journal, NEXT, fetch, mapper)
    with psycopg.connect(journal, autocommit=True) as db:
        db.execute("UPDATE stocker_rebuild.figi_inventory SET listings = listings #- '{0,since}' "
                   "WHERE session = %s", (NEXT,))
        carried = figi_cache.read(db, NEXT).entries[BRK.asset_id]
        assert (carried.observed, carried.since) == (DAY, NEXT)


def test_earlier_observations_only_constrain_reviewed_dates_they_cover(journal):
    fetch = Mock(side_effect=[[asset("OLD")], [asset("NEW")], [asset("NEW")]])
    mapper = Mock(batch_size=10)
    mapper.lookup.return_value = (YES,)
    refresh(journal, DAY, fetch, mapper)
    refresh(journal, NEXT, fetch, mapper)
    current = refresh(journal, NEXT + timedelta(days=2), fetch, mapper)
    key = UUID(int=1)
    with psycopg.connect(journal, autocommit=True) as db:
        figi_cache.confirm_extensions(db, current, {key: NEXT})
        with pytest.raises(PlanningRefused) as refused:
            figi_cache.confirm_extensions(db, current, {key: DAY})
        assert refused.value.reason == "RC1_LISTING_CONFLICT"
    db = Mock()
    figi_cache.confirm_extensions(db, current, {key: current.session})
    db.execute.assert_not_called()
