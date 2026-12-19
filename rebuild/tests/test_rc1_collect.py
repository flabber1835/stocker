from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import rc1_collect as capture, rc1_panel, rc1_project
from stocker_batch.planning import PlanningRefused
from test_rc1_panel import start, following
from test_rc1_prices import NOW
from test_v3_history import initialize
from test_v3_feed import listing, feed
from stocker_batch import execution, v3_posting, v3_feed, rc1_rehearsal as replay


def test_initial_collection_cannot_erase_the_previous_leader(disposable_database, tmp_path, monkeypatch):
    catalog, prices, verified = start()
    day, key = catalog.session, UUID(int=1)
    prices.equities["BIL"] = prices.equities["A0"]
    intervals = capture.Intervals(session=str(day), reference="confirmed", listings={
        k: dict(asset=row[0], first=str(row[1])) for k, row in verified.items()})
    action = dict(id=str(UUID(int=1234)), source_symbol="A0", new_symbol="RIGHT",
                  effective_date=str(day), process_date=str(day))
    groups = {"rights_distributions": [action]}
    monkeypatch.setattr(capture, "MarketData", Mock())
    monkeypatch.setattr(capture.rc1_prices, "capture", Mock(return_value=prices))
    monkeypatch.setattr(capture.rc1_actions, "capture", Mock(return_value=Mock(groups=groups)))
    monkeypatch.setattr(capture.figi_cache, "read", lambda db, date: catalog)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        capture.initialize(db)
        capture.figi_cache.initialize(db)
        capture.collect(disposable_database, tmp_path, day, NOW, intervals=intervals)
        with pytest.raises(PlanningRefused) as error:
            rc1_project.project(db, day, UUID(int=99), Decimal("125000"))
        assert error.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"
        _, state = capture.restore(db, capture.latest(db))
        assert not any(state.series[key].bars)
        assert set(state.origin_history) == {key}
        assert state.origin_history[key].bars == prices.equities["A0"].bars
        assert not db.execute("SELECT 1 FROM stocker_rebuild.rc1_publication").fetchone()
        assert not db.execute("SELECT 1 FROM stocker_sim.cash").fetchone()


@pytest.mark.parametrize("mode", ["manual", "rehearse", "crash", "divergence"])
def test_collect_once_and_pin_prior_close_and_interval_evidence(disposable_database, tmp_path, monkeypatch, mode):
    dsn = disposable_database
    catalog, prices, verified = start()
    day = catalog.session
    evidence = capture.Intervals(
        session=str(day), reference="dated listings",
        listings={key: dict(asset=v[0], first=str(v[1])) for key, v in verified.items()})
    panel = rc1_panel.assemble(catalog, prices, {}, verified=verified)
    current, daily = following(panel)
    for source in (prices, daily):
        source.equities["BIL"] = source.equities["A0"]
    client = Mock()
    monkeypatch.setattr(capture, "MarketData", client)
    monkeypatch.setattr(capture.rc1_prices, "capture", Mock(side_effect=[prices, daily]))
    monkeypatch.setattr(capture.rc1_actions, "capture", Mock(return_value=Mock(groups={})))
    monkeypatch.setattr(capture.figi_cache, "read", lambda db, d: catalog if d == day else current)
    with psycopg.connect(dsn, autocommit=True) as db:
        initialize(db)
        capture.initialize(db)
        capture.figi_cache.initialize(db)
        def collect(stamp=day, evidence=evidence):
            return capture.collect(dsn, tmp_path, stamp, NOW + timedelta(days=1), intervals=evidence)
        with pytest.raises(PlanningRefused) as short:
            collect(evidence=None)
        assert short.value.reason == "RC1_LISTING_HISTORY_REQUIRED"
        row = dict(session=str(day), ticker="A0", asset_id=str(UUID(int=998)))
        def with_record(record):
            return capture.Intervals(session=str(day), reference=evidence.reference, listings=evidence.listings,
                                     observations=[record])
        with pytest.raises(PlanningRefused) as conflict:
            collect(evidence=with_record(row))
        assert conflict.value.reason == "RC1_LISTING_CONFLICT"
        client.assert_not_called()
        assert collect()["status"] == "collected"
        with pytest.raises(PlanningRefused) as changed:
            collect(evidence=with_record(dict(row, ticker="UNRELATED")))
        assert changed.value.reason == "RC1_COLLECTION_CONFLICT"
        assert collect()["status"] == "reused"
        with pytest.raises(PlanningRefused):
            collect(evidence=None)
        with pytest.raises(PlanningRefused):
            collect(current.session, None)
        client.assert_called_once()
        old, state = capture.restore(db, capture.latest(db))
        assert state.series == panel.series
        account = UUID(int=1)
        result = rc1_project.project(db, day, account, Decimal("125000"))
        assert len(result["plan"]["shadow_book"]["entries"]) == 20
        assert result == rc1_project.project(db, day, account, Decimal("125000"))
        for args in [(account, Decimal("124000")), (UUID(int=2), Decimal("125000"))]:
            with pytest.raises(PlanningRefused):
                rc1_project.project(db, day, *args)
        directory = {sid: listing(current.session, asset_id=UUID(sid), ticker=ticker, issuer_id="SID:" + sid,
                                  cusip=ticker.zfill(9)) for sid, ticker in result["plan"]["action_tickers"].items()}
        if mode != "manual":
            review = v3_feed.DistributionReview(session=str(current.session), reference="dated",
                                                listings=directory, ordinary={}, unresolved=())
            monkeypatch.setattr(replay.rc1_universe, "observe", Mock(return_value=current))
            monkeypatch.setattr(replay, "MarketData", client)
            source = feed()
            source.groups = {}
            capture.rc1_actions.capture.return_value = source
            def run(evidence=review):
                return replay.rehearse(dsn, current.session, account, tmp_path, evidence, NOW + timedelta(days=1))
            if mode in ("crash", "divergence"):
                # Both retries must reread the frozen files before attempting publication.
                capture.rc1_prices.capture.side_effect = [daily, daily]
                # On retry the action reader has no source. It returns a local
                # capture whose get() filters stored data without a provider call.
                window = capture.rc1_actions.action_window(current.session, current.session)
                frozen = capture.rc1_actions.Capture(*window, {})
                capture.rc1_actions.capture.side_effect = [source, frozen]
            if mode == "crash":
                with monkeypatch.context() as failed:
                    failed.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
                    with pytest.raises(PlanningRefused, match="simulated fill"):
                        run()
                assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (0,)
            if mode in ("rehearse", "divergence"):
                from stocker_batch import rc1_qualify
                reviews = tmp_path / "reviews"
                reviews.mkdir()
                (reviews / f"{current.session}.json").write_text(review.model_dump_json())
                env = dict(STOCKER_RC1_DIRECTORY=str(tmp_path), STOCKER_RC1_SHADOW_ACCOUNT=str(account))
                def observe():
                    return rc1_qualify.observe(dsn, env, now=NOW + timedelta(days=1))

                if mode == "divergence":
                    original = rc1_project.project
                    calls = []

                    def drift(*args):
                        result = original(*args)
                        calls.append(1)
                        return result if len(calls) == 1 else dict(result, plan_digest="changed")

                    with monkeypatch.context() as changed:
                        changed.setattr(rc1_project, "project", drift)
                        assert observe()["reason"] == "RC1_REPLAY_DIVERGED"
                    assert capture.latest(db)[0] == day
                    assert db.execute("SELECT count(*) FROM stocker_rebuild.rc1_publication").fetchone() == (1,)
                    assert db.execute("SELECT count(*) FROM stocker_sim.closing_equity").fetchone() == (1,)
                from stocker_batch import v3_warmup
                ranking = Mock(wraps=v3_warmup.ranking)
                monkeypatch.setattr(v3_warmup, "ranking", ranking)
                report = observe()
                assert report["replay"] == "matched" and report["capture"]
                stamps = report["checked_utc"]
                assert "first_pass_rolled_back" in stamps and "published" in stamps
                if mode == "rehearse":
                    assert {"review", "inventory", "actions", "sip", "simulation"} <= stamps.keys()
                again = observe()
                assert again["replay"] == "reused" and again["plan_digest"] == report["plan_digest"]
                assert ranking.call_count == 2
                scheduled = [replay.evening(dsn, env, now=NOW + timedelta(days=1)) for _ in range(2)]
                assert scheduled[0]["status"] == "projected" and scheduled[0] == scheduled[1]
            second = run()
            if mode == "rehearse":
                assert scheduled[0]["plan_digest"] == second["plan_digest"]
            assert len(second["plan"]["shadow_book"]["holdings"]) == 20
            from stocker_batch import rc1_report

            snapshot = rc1_report.report(dsn, current.session)
            assert snapshot["status"] == "observed", snapshot
            assert len(snapshot["holdings"]) == 20 and len(snapshot["nav_history"]) == 2
            assert rc1_report.report(dsn, day)["reason"] == "RC1_PANEL_NOT_CURRENT"
            assert run() == second
            with pytest.raises(PlanningRefused):
                run(review.model_copy(update={"reference": "changed"}))
            replay.rc1_universe.observe.assert_called_once()
            source._get_json.assert_called_once()
            if mode in ("crash", "divergence"):
                assert capture.rc1_actions.capture.call_args.args == (tmp_path, None, current.session, current.session)
            assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
            if mode == "rehearse":
                assert capture.rc1_prices.capture.call_count == 2
            return
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,70)", [(s,) for s in directory])
        v3_posting.prepare(db, feed(), current.session, result["request_id"], result["plan_digest"], directory)
        with pytest.raises(PlanningRefused):
            collect(current.session, None)
        client.assert_called_once()
        opening = execution.run_simulated_open(dsn, current.session, v3_digest=result["plan_digest"])
        assert opening["status"] == "reconciled"
        assert collect(current.session, None)["status"] == "collected"
        assert collect(current.session, None)["status"] == "reused"
        assert client.call_count == 2
        with pytest.raises(PlanningRefused):
            rc1_project.project(db, current.session, UUID(int=2))
        second = rc1_project.project(db, current.session, account)
        assert len(second["plan"]["shadow_book"]["holdings"]) == 20
        assert second == rc1_project.project(db, current.session, account)
        assert db.execute("SELECT count(*) FROM stocker_sim.closing_equity").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
        db.execute("UPDATE stocker_rebuild.rc1_panel SET payload = 'bad'")
        with pytest.raises(PlanningRefused):
            collect(current.session, None)
        assert client.call_count == 2
        with pytest.raises(PlanningRefused):
            rc1_project.project(db, current.session, account)


@pytest.mark.parametrize("change", ["ticker", "exchange", "asset_id", "missing"])
def test_external_history_cannot_erase_an_observed_listing_break(disposable_database, tmp_path, monkeypatch, change):
    from psycopg.types.json import Jsonb
    from stocker_batch import figi

    catalog, prices, original = start()
    day = catalog.session
    source = Mock(side_effect=AssertionError("no provider before resolving the listing break"))
    monkeypatch.setattr(capture, "MarketData", source)
    monkeypatch.setattr(capture.figi_cache, "read", lambda db, date: catalog)
    evidence = capture.Intervals(session=str(day), reference="independent",
                                 listings={k: dict(asset=a, first=str(first)) for k, (a, first, _) in original.items()})
    rows = [v.asset.model_dump(mode="json") for v in evidence.listings.values()]
    with psycopg.connect(disposable_database, autocommit=True) as db:
        initialize(db)
        capture.initialize(db)
        capture.figi_cache.initialize(db)
        def save(delta):
            db.execute("INSERT INTO stocker_rebuild.figi_inventory VALUES (%s,%s,%s)",
                       (day - timedelta(days=delta), figi.POLICY, Jsonb(rows)))
        save(1)
        if change == "missing":
            rows.pop()
        else:
            rows[-1][change] = str(UUID(int=820)) if change == "asset_id" else "OTHER"
        save(5)
        with pytest.raises(PlanningRefused) as refusal:
            capture.collect(disposable_database, tmp_path, day, NOW, intervals=evidence)
        assert refusal.value.reason == "RC1_LISTING_CONFLICT"
        assert capture.latest(db) is None
    source.assert_not_called()
