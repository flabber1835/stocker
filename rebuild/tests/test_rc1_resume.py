"""Interrupt a real simulator process and recover from the frozen evening files."""

from decimal import Decimal
import json
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, rc1_rehearsal as daily, rc1_prices, rc1_actions
from stocker_batch.planning import PlanningRefused
from cli_helpers import crash_morning
from test_rc1_rehearsal_actions import Rehearsal


def test_resume_needs_original_inputs_before_more_fills(disposable_database, monkeypatch, tmp_path):
    dsn = disposable_database
    prices, actions = rc1_prices.capture, rc1_actions.capture
    with psycopg.connect(dsn, autocommit=True) as db:
        r = Rehearsal(db, dsn, tmp_path, monkeypatch)
        r.next()
        monkeypatch.setattr(rc1_prices, "capture", prices)
        monkeypatch.setattr(rc1_actions, "capture", actions)
        env = dict(STOCKER_RC1_DIRECTORY=str(tmp_path), STOCKER_RC1_SHADOW_ACCOUNT=str(r.account))
        path = tmp_path / "reviews" / f"{r.day}.json"
        path.parent.mkdir()

        def run():
            return daily.evening(dsn, env, now=r.now())

        def fills():
            return dict(db.execute("SELECT client_order_id, shares FROM stocker_sim.fills"))

        def bars(symbols, days, adjustment, close):
            return {t: {d: dict(o=Decimal(400), c=price, v=Decimal(1000000)) for d in days} for t in symbols}

        price = Decimal(400)
        provider = Mock()
        provider.historical_rows.side_effect = bars
        provider._get_json.return_value = dict(corporate_actions={}, next_page_token=None)
        daily.MarketData.return_value = daily.rc1_collect.MarketData.return_value = provider
        assert run()["reason"] == "RC1_DISTRIBUTION_REVIEW_REQUIRED"
        r.observe.assert_not_called()
        path.write_text(json.dumps(r.review))
        with monkeypatch.context() as failed:
            failed.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
            assert run()["reason"] == "RC1_OPENING_UNRESOLVED"
        plan, = db.execute("SELECT plan_digest FROM stocker_rebuild.rc1_rehearsal").fetchone()
        crash_morning(dsn, r.day, "buy_by_notional", v3_digest=plan)
        partial = fills()
        assert len(partial) == 1
        submit = Mock(wraps=execution.buy_by_notional)
        monkeypatch.setattr(execution, "buy_by_notional", submit)
        daily.MarketData.side_effect = daily.rc1_collect.MarketData.side_effect = AssertionError
        r.observe.side_effect = AssertionError
        provider.reset_mock()

        def blocked(reason):
            result = run()
            assert result["status"] == "blocked" and result["reason"] == reason
            assert fills() == partial
            submit.assert_not_called()
            assert db.execute("SELECT count(*) FROM stocker_rebuild.rc1_publication").fetchone() == (1,)

        batches = sorted(tmp_path.glob("*.gz"))
        assert len(batches) == 4  # SPY, equities, and one action file per calendar year
        for batch in batches:
            batch.rename(tmp_path / "missing")
            blocked("RC1_ACTION_CAPTURE_MISSING" if batch.name.startswith("actions-") else "RC1_PRICE_CAPTURE_MISSING")
            (tmp_path / "missing").rename(batch)
        provider.historical_rows.assert_not_called()
        provider._get_json.assert_not_called()

        # A different, internally valid capture for the same date cannot substitute.
        alternate = tmp_path / "other"
        price = Decimal(405)
        prices(alternate, provider, r.day, set(r.prices.equities), r.now(), initial=False)
        provider._get_json.return_value = dict(
            corporate_actions={"cash_dividends": [dict(symbol="ABC", ex_date=str(r.day), process_date=str(r.day),
                                                       id="00000000-0000-0000-0000-000000000913")]},
            next_page_token=None)
        provider._get_json.side_effect = lambda origin, path, params: (
            provider._get_json.return_value if params["start"] <= str(r.day) <= params["end"]
            else dict(corporate_actions={}, next_page_token=None))
        actions(alternate, provider, r.day, r.day)
        differences = 0
        for batch in alternate.glob("*.gz"):
            saved = tmp_path / batch.name
            original = saved.read_bytes()
            if batch.read_bytes() == original:
                continue
            differences += 1
            saved.write_bytes(batch.read_bytes())
            blocked("RC1_CAPTURE_CHANGED")
            saved.write_bytes(original)
        assert differences == 3

        # Interrupt after the remaining fills, before the rolling panel is updated.
        with monkeypatch.context() as failed:
            failed.setattr(daily.rc1_collect, "collect", Mock(side_effect=OSError))
            assert run()["status"] == "blocked"
        assert len(fills()) == 20
        missing = next(tmp_path.glob("actions-*.gz"))
        missing.rename(tmp_path / "missing")
        with pytest.raises(PlanningRefused) as failure:
            daily.rc1_collect.collect(dsn, tmp_path, r.day, r.now())
        assert failure.value.reason == "RC1_ACTION_CAPTURE_MISSING"
        (tmp_path / "missing").rename(missing)

        result = run()
        assert result["status"] == "projected"
        assert run() == result
        assert len(fills()) == 20 and partial.items() <= fills().items()
        assert submit.call_count == 19
        assert not set(partial).intersection(call.args[1] for call in submit.call_args_list)
        assert r.cash() == 0
