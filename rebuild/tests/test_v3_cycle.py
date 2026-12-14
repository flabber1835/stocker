from decimal import Decimal
from unittest.mock import Mock

import psycopg
import pytest

from stocker_batch import execution, paper_open, postgres, sentinel_checkpoints as journal
from stocker_batch import sentinel_replay, v3_cycle, wealth_v3
from stocker_batch.planning import PlanningRefused
from v3_cycle_case import OPEN, encode, seed


def test_split_and_dividend_before_sentinel_and_cached_retry(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        data = seed(db)
        result = v3_cycle.project(db, encode(data))
        plan = result["plan"]
        assert result["status"] == "projected" and plan["target_session"] == OPEN.isoformat()
        assert (plan["target_core_exposure"], plan["bil_weight"]) == ("0.55", "0.45")
        book = wealth_v3.Book.model_validate(plan["shadow_book"])
        lot, = book.holdings
        assert (lot.shares, lot.age, lot.peak) == (Decimal("11.25"), 4, 105)
        assert book.cash == 190 and book.claims[0].amount == Decimal("22.5")
        assert (plan["shadow_nav"], plan["shadow_peak_nav"]) == ("1000", "1250")
        entry, = book.entries
        assert (entry.security_id, entry.intended) == ("NEW", 50)
        assert paper_open.load_plan(db, None, OPEN, result["request_id"])["reason"] == "INVALID_SAVED_PLAN"

    assert execution.run_simulated_open(disposable_database, OPEN)["reason"] == "INVALID_SAVED_PLAN"

    for module, name in [(wealth_v3, "advance"), (sentinel_replay, "advance_verified")]:
        monkeypatch.setattr(module, name, Mock(side_effect=AssertionError("recomputed")))
    with psycopg.connect(disposable_database, autocommit=True) as db:
        assert v3_cycle.project(db, encode(dict(reversed(data.items())))) == result
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (2,)
        db.execute(f"UPDATE {postgres.TABLE} SET result = result #- '{{plan,shadow_book,cash}}'")
        with pytest.raises(PlanningRefused, match="projection"):
            v3_cycle.project(db, encode(data))


def test_incomplete_close_or_failed_publication_leaves_no_new_checkpoint(disposable_database, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        data = seed(db)
        for bad in (dict(checkpoint_id="0" * 64), dict(prior_peak="1500"),
                    dict(signals=dict(data["signals"], session="2026-07-17")),
                    dict(signals=dict(data["signals"], target=1)),
                    dict(market=dict(data["market"], signals={})),
                    dict(market=dict(data["market"], events=data["market"]["events"] * 2))):
            with pytest.raises(ValueError):
                v3_cycle.project(db, encode(data | bad))
        monkeypatch.setattr(postgres, "save_result", Mock(side_effect=RuntimeError("interrupted")))
        with pytest.raises(RuntimeError, match="interrupted"):
            v3_cycle.project(db, encode(data))
        assert db.execute(f"SELECT count(*) FROM {journal.TABLE}").fetchone() == (1,)
        assert db.execute(f"SELECT count(*) FROM {postgres.TABLE}").fetchone() == (0,)


@pytest.mark.parametrize(("price", "target", "peak"), [("70", "0.55", "1250"), ("100", "1", "1337.5")])
def test_divergence_uses_post_split_closing_value(disposable_database, price, target, peak):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        data = seed(db, prior_leadership=.01)
        data["market"]["securities"]["SNEX"]["raw_close"] = price
        plan = v3_cycle.project(db, encode(data))["plan"]
        assert (plan["target_core_exposure"], plan["shadow_peak_nav"]) == (target, peak)
        assert len(plan["shadow_book"]["entries"]) == 1
        data["market"]["session"] = data["signals"]["session"] = OPEN.isoformat()
        data["prior"]["session"] = "2026-07-20"
        with pytest.raises(PlanningRefused, match="bootstrap"):
            v3_cycle.project(db, encode(data))


def test_numeric_input_cannot_round_onto_a_saved_cash_balance(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        raw = encode(seed(db))
        accepted = raw.replace(b'"190"', b'190.0')
        different = raw.replace(b'"190"', b'190.00000000000000001')
        assert Decimal(v3_cycle.project(db, accepted)["plan"]["shadow_book"]["cash"]) == 190
        with pytest.raises(ValueError, match="decimal string"):
            v3_cycle.project(db, different)
