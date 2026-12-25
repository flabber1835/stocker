"""Rebuild the prior decision from a real published simulator cycle."""

from copy import deepcopy
from dataclasses import replace
import json
from uuid import UUID

import psycopg
import pytest

from stocker_batch import postgres, rc1_actions, rc1_collect, rc1_daily, rc1_prior_decision, sentinel_replay, v3_cycle
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_rc1_rehearsal_actions import Rehearsal


def _screen(series, day):
    return replace(series, valid_from=day, bars=(None,) * len(series.bars))


def test_only_unused_price_may_disappear_from_prior_close(disposable_database, tmp_path, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch)
        r.next()
        # A first-day listing has a positive closing signal but no ranking history.
        key = UUID(int=901)
        entries = r.catalog.entries.copy()
        old = entries[UUID(int=1)]
        fresh = old.asset.model_copy(update=dict(asset_id=key, ticker="FRESH"))
        entries[key] = replace(old, asset=fresh, since=r.day, observed=r.day)
        r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=entries)
        r.prices.equities[fresh.ticker] = r.prices.equities[old.asset.ticker]
        code = "037833100"
        cash = dict(symbol="FRESH", cusip=code, id=str(UUID(int=80)), rate=1, ex_date=str(r.day),
                    process_date=str(r.day), record_date=str(r.day), payable_date=str(r.day))
        r.actions = {"cash_dividends": [cash]}
        prior, prices, actions = r.day, r.prices, r.actions

        def stored(root, src, day, *args, **kwargs):
            assert src is None
            return prices if day == prior else r.prices

        monkeypatch.setattr(rc1_collect.rc1_prices, "capture", stored)
        monkeypatch.setattr(rc1_actions, "capture", lambda root, src, a, b: rc1_actions.Capture(
            *action_window(a, b), actions if b == prior else r.actions))
        rc1_daily.capture_day(db, tmp_path, r.day, r.now(), clock=r.now)
        assert r.close() == "1"

        row = rc1_collect.latest(db)
        assert row[0] == r.day and not row[1]
        _, rolling = rc1_collect.restore(db, row)
        request, digest, frozen = db.execute(f"""
            SELECT p.request_id, p.plan_digest, c.frozen_input->>'snapshot'
            FROM stocker_rebuild.rc1_publication p JOIN {postgres.TABLE} c USING (request_id)
            WHERE p.session=%s AND p.account=%s AND p.seed IS NULL
        """, (r.day, r.account)).fetchone()
        day = closing_calendar(r.day).next_session(r.day).date()
        plan = v3_cycle.approved(db, day, request, digest)
        snapshot = json.loads(frozen)
        assert str(key) in snapshot["signals"]["prices"]
        assert str(key) not in snapshot["market"]["securities"]
        assert str(key) not in plan["measurement_state"]["prices"]
        assert str(key) not in plan["action_tickers"]
        screened = _screen(rolling.series[key], r.day)
        r.next()
        dividend = cash | dict(id=str(UUID(int=81)), rate=2, additional_rate=1)
        r.actions = actions | {"stock_dividends": [dividend]}
        rc1_daily.capture_day(db, tmp_path, r.day, r.now(), clock=r.now)
        assert r.close() == "1"
        _, latest = rc1_collect.restore(db, rc1_collect.latest(db))
        assert latest.series[key].bars[-1].session == day
        assert not any(latest.series[key].bars[:-1])

        with db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            rc1_prior_decision.require_unchanged(db, row, r.account, plan, key, screened, code)
        assert rc1_collect.latest(db)[0] == day
        assert v3_cycle.approved(db, day, request, digest) == plan

        altered = deepcopy(plan)
        altered["measurement_state"]["levels"][-1] += 0.01
        with pytest.raises(PlanningRefused):
            rc1_prior_decision.require_unchanged(db, row, r.account, altered, key, screened, code)
        with pytest.raises(PlanningRefused):
            held_code = next(iter(r.directory.values()))["cusip"]
            rc1_prior_decision.require_unchanged(db, row, r.account, plan, key, screened, held_code)

        # An unheld leader still contributes a return to the measured market.
        measured = UUID(min(plan["measurement_state"]["prices"].keys() - plan["action_tickers"].keys()))
        with pytest.raises(PlanningRefused):
            rc1_prior_decision.require_unchanged(
                db, row, r.account, plan, measured, _screen(rolling.series[measured], prior), code)

        # Two identical reconstructions can still disagree with the actual saved
        # checkpoint even when they select exactly the original exposure.
        advance = sentinel_replay.advance_verified

        def altered_checkpoint(*args, **kwargs):
            decision = advance(*args, **kwargs)
            old = decision.checkpoint
            return replace(decision, checkpoint=replace(old, divergence=not old.divergence))

        monkeypatch.setattr(sentinel_replay, "advance_verified", altered_checkpoint)
        with pytest.raises(PlanningRefused) as refused:
            rc1_prior_decision.require_unchanged(db, row, r.account, plan, key, screened, code)
        assert refused.value.reason == "RC1_PRIOR_ACTION_CONFLICT"
