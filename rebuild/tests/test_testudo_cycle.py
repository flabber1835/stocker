"""A separate simulated account cannot modify the Testudo strategy."""

from decimal import Decimal as D, localcontext
from hashlib import sha256

import psycopg
import pytest

from stocker_batch import testudo, testudo_cycle as cycle, testudo_daily as daily
from stocker_batch.planning import closing_calendar
from stocker_batch.v3_actions import Dividend
import test_rc1_formation as formation
from test_testudo_daily import initialize, snapshot, tape


@pytest.fixture(scope="module")
def mature():
    cal = closing_calendar(testudo.ORIGIN)
    days = tuple(cal.sessions_window(testudo.ORIGIN, -300).date) + tuple(cal.sessions_window(testudo.ORIGIN, 129).date)[1:]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(formation, "DAYS", days)
        return list(testudo.sessions(formation.panel()))[-3:]


def start(db, frame, cash=D("125000")):
    original = initialize(db, frame)
    return cycle.initialize(db, origin=original.key, close_market=frame.close.market,
                            cash=cash, bill_close=D(100), evidence_sha256="0" * 64)


def run(db, seed, prior, frame, **changes):
    raw = tape(frame)
    args = dict(bill_open=D(100), bill_close=D(101), bill_per_share=D(0),
                evidence_sha256=sha256(raw).hexdigest())
    return cycle.append(db, raw, origin=seed.key, predecessor=prior.key, **(args | changes))


def test_restart_reconcile_and_retry(mature, disposable_database):
    initial, first, second = mature
    with psycopg.connect(disposable_database) as db:
        seed = start(db, initial)
        with pytest.raises(ValueError, match="consecutive"):
            run(db, seed, seed, second)
        one = run(db, seed, seed, first)
        assert one.shadow.state == snapshot(first) and one.opening.fills
        assert run(db, seed, seed, first) == one
        for change in (dict(evidence_sha256="b" * 64), dict(bill_open=D(99)), dict(bill_per_share=D(".1"))):
            with pytest.raises(ValueError, match="conflicting"):
                run(db, seed, seed, first, **change)
        with localcontext() as ctx:
            ctx.prec = 64
            prices = {sid: row.raw_close for sid, row in first.close.market.securities.items()}
            prices["BIL"] = D(101)
            assert one.account.cash >= 0
            assert one.equity_close == one.account.cash + sum(
                q * prices[k] for k, q in one.account.positions.items())
    with psycopg.connect(disposable_database) as db:
        restored = cycle.resume(db, origin=seed.key)
        assert restored == one
        last = run(db, seed, restored, second)
        assert last.shadow.state == snapshot(second)
        with pytest.raises(ValueError, match="conflicting"):
            run(db, seed, seed, first)
        with pytest.raises(ValueError, match="origin"):
            cycle.resume(db, origin=one.key)


@pytest.mark.parametrize("field", ["fees", "exposure", "receivable", "equity_open", "carry"])
def test_account_failure_rolls_back_shadow_and_detects_unpaired_advance(mature, disposable_database, monkeypatch, field):
    initial, first, _ = mature
    with psycopg.connect(disposable_database, autocommit=True) as db:
        seed = start(db, initial, D("75000"))
        simulate = cycle.fills.simulate

        def corrupt(*args, **kwargs):
            result = simulate(*args, **kwargs)
            if field == "carry":
                carry = result.account.carry | {next(iter(result.account.positions)): D(120)}
                return result.model_copy(update={"account": result.account.model_copy(update={"carry": carry})})
            if field in {"exposure", "receivable"}:
                value = getattr(result.account, field)
                changed = (D(1) if value != 1 else D(".55")) if field == "exposure" else value + 1
                return result.model_copy(update={"account": result.account.model_copy(update={field: changed})})
            return result.model_copy(update={field: getattr(result, field) + 1})

        with monkeypatch.context() as patch:
            patch.setattr(cycle.fills, "simulate", corrupt)
            with pytest.raises(ValueError, match="simulated opening does not reconcile"):
                run(db, seed, seed, first)
        assert cycle.resume(db, origin=seed.key) == seed
        daily.append(db, tape(first), origin=seed.shadow.key, predecessor=seed.shadow.key)
        with pytest.raises(ValueError, match="unpaired"):
            cycle.resume(db, origin=seed.key)


def test_dividend_accrues_on_pre_opening_units_only(mature, disposable_database):
    initial, first, second = mature
    with psycopg.connect(disposable_database) as db:
        seed = start(db, initial)
        one = run(db, seed, seed, first, bill_per_share=D(1))
        assert not one.account.receivable
        sid = next(k for k in one.account.positions if k != "BIL")
        ex = daily.Tape.model_validate_json(tape(second))
        dividend = Dividend(security_id=sid, per_share=D(2), source="distribution")
        market = ex.market.model_copy(update={"events": (dividend,)})
        raw = daily.Tape(market=market, window=ex.window).model_dump_json().encode()
        last = cycle.append(db, raw, origin=seed.key, predecessor=one.key, bill_open=D(101), bill_close=D(100),
                            bill_per_share=D(".4"), evidence_sha256=sha256(raw).hexdigest())
        expected = 2 * one.account.positions[sid] + D(".4") * one.account.positions.get("BIL", 0)
        assert last.account.receivable == expected


def test_altered_cycle_history_and_invalid_seed(mature, disposable_database):
    initial, first, _ = mature
    with psycopg.connect(disposable_database, autocommit=True) as db:
        original = initialize(db, initial)
        with pytest.raises(ValueError, match="mature"):
            cycle.initialize(db, origin=original.key, close_market=first.close.market,
                             cash=D(10000), bill_close=D(100), evidence_sha256="0" * 64)
        seed = cycle.initialize(db, origin=original.key, close_market=initial.close.market,
                                cash=D(10000), bill_close=D(100), evidence_sha256="0" * 64)
        assert run(db, seed, seed, first).shadow.state == snapshot(first)
        db.execute("UPDATE testudo_research.cycles SET payload=%s WHERE key=%s", (b"{}", seed.key))
        with pytest.raises(ValueError, match="broken"):
            cycle.resume(db, origin=seed.key)
