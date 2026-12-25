"""A legal merger can predate the actual transition between traded listings."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import rc1_actions, rc1_daily, rc1_evidence, rc1_rehearsal, rc1_restart
from stocker_batch import rc1_leader_delivery as delivery
from stocker_batch.alpaca_data import PAPER_ORIGIN, action_window
from stocker_batch.planning import PlanningRefused
from test_rc1_rehearsal_actions import Rehearsal


@pytest.mark.parametrize("change", [
    dict(acquiree_rate=Decimal(2), acquirer_rate=Decimal(2)),
    dict(effective_date="2026-05-04"), dict(effective_date="unknown"), dict(payable_date="2026-04-30"),
])
def test_ambiguous_or_unequal_delivery_blocked(change):
    row = dict(id=str(UUID(int=1)), process_date="2026-05-01", effective_date="2026-04-29",
               payable_date="2026-05-01", acquirer_rate=Decimal(1), acquiree_rate=Decimal(1), acquiree_symbol="OLD")
    with pytest.raises(PlanningRefused) as blocked:
        delivery.events({"stock_mergers": [row | change]}, date(2026, 5, 1), {"OLD"})
    assert blocked.value.reason == "RC1_LEADER_EXCHANGE_UNRESOLVED"


@pytest.mark.parametrize("change", [
    dict(effective_date="unknown"), dict(process_date="2026-05-01"), dict(payable_date="2026-05-01"),
    dict(acquiree_symbol="OTHER", id=str(UUID(int=1))),
])
def test_ambiguous_date_competing_delivery_or_revised_id(change):
    row = dict(id=str(UUID(int=2)), acquiree_symbol="OLD", effective_date="2026-04-21",
               process_date="2026-04-21")
    with pytest.raises(PlanningRefused) as blocked:
        delivery._conflicts({"stock_mergers": [row | change]}, {"OLD"}, set(), "2026-04-29",
                            date(2026, 5, 1), {str(UUID(int=1)): "expected"}, prior=True)
    assert blocked.value.reason == "RC1_LEADER_EXCHANGE_UNRESOLVED"


def _seal(r, batches):
    batches[r.day] = r.prices, rc1_actions.Capture(*action_window(r.day, r.day), r.actions)
    rc1_daily.capture_day(r.db, r.root, r.day, r.now(), clock=r.now)
    (r.root / "reviews" / f"{r.day}.json").write_text(json.dumps(r.review))
    return sha256(rc1_daily.receipt_path(r.root, r.day).read_bytes()).hexdigest()


@pytest.mark.parametrize("reuse", [True, False])
def test_delayed_leader_exchange_uses_sealed_transition_once(disposable_database, tmp_path, monkeypatch, reuse):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch, extra_listing=True)
        (tmp_path / "reviews").mkdir()
        # Keep each sealed input available independently of the fixture's current day.
        batches = {}
        monkeypatch.setattr(rc1_rehearsal.rc1_prices, "capture",
                            lambda root, source, day, *args, **kwargs: batches[day][0])
        monkeypatch.setattr(rc1_actions, "capture", lambda root, source, a, b: batches[a][1])
        effective = str(r.day)
        r.next()
        seals = {str(r.day): _seal(r, batches)}
        assert r.close() == "1"
        prior = r.plan["measurement_state"]
        nav = r.plan["shadow_nav"]
        retiring = sorted(prior["prices"].keys() - r.plan["action_tickers"].keys())[:2]
        r.next()
        entries = r.catalog.entries.copy()
        old = [entries.pop(UUID(sid)) for sid in retiring]
        key = UUID(int=902)
        symbol = old[0].asset.ticker if reuse else "NEW"
        asset = old[0].asset.model_copy(update=dict(asset_id=key, ticker=symbol))
        entries[key] = replace(old[0], asset=asset, since=r.day, observed=r.day)
        r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=entries)
        for item in old:
            quote = r.prices.equities.pop(item.asset.ticker)
        bar = quote.bars[-1].model_copy(update=dict(raw_close=Decimal(440), signal_close=440.))
        r.prices.equities[symbol] = quote.model_copy(update=dict(bars=(bar,)))

        codes = ("000000018", "000000026", "000000034")
        assert all(map(rc1_evidence.valid_cusip, codes))
        rows = [dict(id=str(UUID(int=910+i)), effective_date=effective, process_date=str(r.day),
                     payable_date=str(r.day), acquiree_symbol=item.asset.ticker, acquiree_cusip=codes[i],
                     acquiree_rate=Decimal(1), acquirer_symbol=symbol, acquirer_cusip=codes[-1],
                     acquirer_rate=Decimal(1)) for i, item in enumerate(old)]
        r.actions = dict(stock_mergers=rows)
        seals[str(r.day)] = _seal(r, batches)
        source = rc1_rehearsal.MarketData.return_value
        monkeypatch.setattr(rc1_rehearsal.rc1_leaders, "datetime", Mock(now=Mock(return_value=r.now())))
        identities = {"/v2/assets/" + code: {
            "id": str(a.asset_id), "class": "us_equity", "symbol": a.ticker, "exchange": a.exchange,
            "status": "active" if a.asset_id == key else "inactive", "cusip": code,
        } for code, a in zip(codes, [old[0].asset, old[1].asset, asset], strict=True)}

        def lookup(origin, path, params):
            assert origin == PAPER_ORIGIN and not params
            return identities[path]

        source._get_json.side_effect = lookup
        source.get.return_value = dict(corporate_actions=dict(stock_mergers=[rows[0]]))
        assert r.run()["reason"] == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        assert not db.execute("SELECT 1 FROM stocker_rebuild.rc1_rehearsal WHERE session=%s", (r.day,)).fetchone()
        source.reset_mock()
        source.get.return_value = dict(corporate_actions=dict(stock_mergers=rows))
        with monkeypatch.context() as crash:
            crash.setattr(rc1_rehearsal.execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
            assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"
        assert source.get.called and source._get_json.call_count == 3
        marks, confirmation = db.execute("""
            SELECT leader_marks, leader_confirmation FROM stocker_rebuild.rc1_rehearsal WHERE session=%s
        """, (r.day,)).fetchone()
        assert set(marks) == set(retiring)
        assert confirmation["delivery"]["receipts"] == seals
        assert confirmation["delivery"]["events"] == {
            row["id"]: rc1_actions.fingerprint("stock_mergers", row) for row in rows}
        monkeypatch.setattr(rc1_rehearsal, "MarketData", Mock(side_effect=AssertionError("unexpected refetch")))
        receipt = rc1_daily.receipt_path(tmp_path, date.fromisoformat(min(seals)))
        original = receipt.read_bytes()
        receipt.write_bytes(original + b" ")
        assert r.run()["status"] == "blocked"
        receipt.write_bytes(original)
        assert r.close() == "1"
        state = r.plan["measurement_state"]
        assert state["levels"][-1] == pytest.approx(prior["levels"][-1] * (1 + 2 * .1 / 25))
        assert not set(state["prices"]).intersection([*retiring, str(key)])
        assert r.plan["shadow_nav"] == nav and r.cash() == 0
        monkeypatch.setattr(rc1_restart, "datetime", Mock(now=Mock(return_value=r.now())))
        rc1_restart.verify_backup(db, r.account, r.day, r.day, source_root=tmp_path)
