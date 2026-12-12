"""Capture an ordinary dividend from the pinned V5 Wealth Core session step."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from capture_legacy_held_session import REFERENCE, money


CASE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "cash-dividend.json"


def capture(legacy: Path) -> dict:
    revision = subprocess.check_output(["git", "-C", str(legacy), "rev-parse", "HEAD"], text=True).strip()
    if revision != REFERENCE:
        raise ValueError(f"Expected legacy reference {REFERENCE}, got {revision}")
    subprocess.run(["git", "-C", str(legacy), "diff", "--quiet", "HEAD", "--", "sentinel", "shared"], check=True)
    sys.path[:0] = [str(legacy), str(legacy / "shared")]

    from sentinel.strategy import production_strategy
    from stock_strategy_shared.wealth_core import v5
    from stock_strategy_shared.wealth_core.adapter import step_session
    from stock_strategy_shared.wealth_core.engine import SecurityBar
    from stock_strategy_shared.wealth_core.ledger import Ledger
    from stock_strategy_shared.wealth_core.median5 import fresh
    from stock_strategy_shared.wealth_core.prices import DailyBar
    from stock_strategy_shared.wealth_core.state import HoldingEpisode, PortfolioState

    payload = CASE.read_bytes()
    case = json.loads(payload)
    _, identity = production_strategy()
    symbol, prior_session = case["symbol"], case["prior_session"]
    issuer = f"SID:{symbol}"
    shares, prior_close = float(case["shares"]), float(case["prior_close"])
    close = float(case["ex_date_close"])
    state = PortfolioState.fresh(float(case["starting_cash"]), entry_sizing_profile=v5.PROFILE)
    state.initialized = True
    state.median5 = fresh()
    state.median5["formation_started"] = True
    state.slots[0].occupied_by = symbol
    state.episodes[0] = HoldingEpisode(symbol, symbol, issuer, 0, "2026-11-20", prior_session,
                                      prior_close, prior_close, shares, shares,
                                      episode_peak_split_adjusted_close=prior_close)
    config = v5.config()
    pending, last_known, ledger = [], {symbol: prior_close}, Ledger()

    def step(session: str, rate: float) -> dict:
        bar = DailyBar(symbol, symbol, issuer, session, close, close, close, dividend_per_share=rate)
        candidate = SecurityBar(symbol, symbol, issuer, [close], close, eligible=False)
        result = step_session(session=session, state=state, bars=[bar], security_bars=[candidate],
                              pending=pending, ledger=ledger, last_known=last_known, cfg=config,
                              strategy_id=identity["strategy"], strategy_version=1)
        nav = result.resolved_equity
        assert nav is not None
        intent, reason = v5.admission(equity=nav, cash=state.cash, price=float(case["candidate_price"]))
        return {"session": session, "cash": money(state.cash), "nav": money(nav),
                "receivable": money(ledger.receivable_total()),
                "candidate_intent": None if intent is None else money(intent),
                "admission_reason": reason}

    ex_date = step(case["ex_date"], float(case["cash_per_share"]))
    ledger = Ledger.from_dict(json.loads(json.dumps(ledger.to_dict())))
    payment = step(case["next_session"], 0.0)
    return {"reference_commit": revision, "fixture_sha256": hashlib.sha256(payload).hexdigest(),
            "ex_date": ex_date, "payment": payment,
            "ledger": [event.event_type.name for event in ledger.events]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.legacy_checkout.resolve()), indent=2, sort_keys=True))
