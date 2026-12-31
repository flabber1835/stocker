"""Run fixed synthetic cases with no input, order output, broker or live database."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
import json
from uuid import UUID

from .guard import Evidence, Line, Plan, Holding, Sale, evaluate, fingerprint


def sample(case):
    if case not in ("formation", "sale", "posted"):
        raise ValueError("unknown exercise")
    now = datetime(2026, 12, 31, 14, 35, tzinfo=UTC)
    if case == "sale":
        now -= timedelta(seconds=2)
    initial = case == "formation"
    posted = case == "posted"
    cash = D("10000.10") if initial else D("0.00")
    bill = UUID(int=103)
    lines = (
        Line(raw_close=D("100.003"), asset=UUID(int=101), symbol="AAA", start=D(0), sell=D(0), buy=D("5500.00")),
        Line(raw_close=D("100.003"), asset=bill if initial else UUID(int=102), symbol="BIL" if initial else "BBB",
             start=D(0), sell=D(0), buy=D("4500.00")),
    )
    if not initial:
        lines += (Line(raw_close=D("100.003"), asset=bill, symbol="BIL", start=D(100), sell=D(100), buy=D(0)),)
    plan = Plan(account=UUID(int=1), close=date(2026, 12, 30), opening=now.date(), lineage="a" * 64,
                capital=D("10000.00"), exposure=D("0.55") if initial else D(1), reuse_posted=True,
                cash=cash, power=cash, settled=cash, lines=lines)
    sales = (Sale(asset=bill, broker=UUID(int=9801), quantity=D(100), gross=D("10000.30"),
                  fee=D("0.20"), filled=now - timedelta(seconds=1)),) if posted else ()
    inventory = tuple(Holding(asset=line.asset, symbol=line.symbol, observed=now,
                         eligible_fractional_us_equity=True, position=D(0) if posted else line.start)
                   for line in lines)
    balance = D("10000.10") if posted else cash
    evidence = Evidence(account=plan.account, plan_hash=fingerprint(plan), lineage=plan.lineage,
                        approved_cap=plan.capital, observed=now, market_open=True, held=True,
                        trading=False, incident=False, independent_close=True, restored_lineage=plan.lineage,
                        roth_active_unrestricted_usd=True, fractional=True, multiplier=1, max_multiplier=1,
                        exclusive=True, reconciled=True, open_orders=0, pending_transfer=False,
                        commitments=D(0), cash=balance, power=balance, settled=cash, inventory=inventory, sales=sales)
    return plan, evidence, now


def exercise():
    checks = 0
    for case, expected in (("formation", "buy"), ("sale", "sell"), ("posted", "buy")):
        plan, e, now = sample(case)
        for change, stage in (({}, expected), ({"trading": True}, "hold"), ({"incident": True}, "hold"),
                              ({"open_orders": 1}, "hold"), ({"independent_close": False}, "hold"),
                              ({"reconciled": False}, "hold"), ({"power": e.power + D("0.01")}, "hold")):
            result = evaluate(plan, e.model_copy(update=change), now)
            if result.stage != stage or result.trading or not result.held:
                raise ValueError("held rehearsal failed")
            checks += 1
    return {"synthetic_cases": checks, "held": True, "trading": False}


if __name__ == "__main__":
    print(json.dumps(exercise(), sort_keys=True))
