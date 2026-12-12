"""Capture the retained V5 admission case against the pinned legacy engine."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from capture_legacy_held_session import REFERENCE, money

CASE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "v5-admission.json"
SOURCE_CASE = "tests/v5/test_v5.py::test_close_admission_has_no_bound_quantity_and_open_reprices"


def capture(legacy: Path) -> dict:
    revision = subprocess.check_output(["git", "-C", str(legacy), "rev-parse", "HEAD"], text=True).strip()
    if revision != REFERENCE:
        raise ValueError(f"Expected legacy reference {REFERENCE}, got {revision}")
    subprocess.run(["git", "-C", str(legacy), "diff", "--quiet", "HEAD", "--", "sentinel", "shared"], check=True)
    sys.path[:0] = [str(legacy), str(legacy / "shared")]

    from sentinel.strategy import production_strategy
    from stock_strategy_shared.wealth_core import v5
    from stock_strategy_shared.wealth_core.adapter import PendingOrder, step_session
    from stock_strategy_shared.wealth_core.engine import SecurityBar
    from stock_strategy_shared.wealth_core.ledger import Ledger
    from stock_strategy_shared.wealth_core.median5 import fresh
    from stock_strategy_shared.wealth_core.prices import DailyBar
    from stock_strategy_shared.wealth_core.state import PortfolioState

    _, identity = production_strategy()
    case = json.loads(CASE.read_bytes())
    symbol = case["candidate"]
    issuer = f"SID:{symbol}"
    state = PortfolioState.fresh(float(case["starting_cash"]), 20, entry_sizing_profile=v5.PROFILE)
    state.initialized = True
    state.median5 = fresh()
    state.median5["formation_started"] = True
    pending, last_known, ledger = [], {}, Ledger()

    def step(name, candidates=()):
        row = case[name]
        bar = DailyBar(symbol, symbol, issuer, row["session"], raw_open=float(row.get("raw_open", row["raw"])),
                       raw_mark_close=float(row["raw"]), signal_close_split_adj_div_unadj=float(row["signal"]))
        result = step_session(session=row["session"], state=state, bars=[bar], security_bars=list(candidates),
                              pending=pending, ledger=ledger, last_known=last_known, cfg=v5.config(),
                              strategy_id=identity["strategy"], strategy_version=1)
        return {"session": row["session"], "cash": money(state.cash), "nav": money(result.estimated_equity),
                "holdings": {ep.security_id: {"shares": money(ep.current_shares),
                                              "peak_signal_close": money(ep.episode_peak_split_adjusted_close),
                                              "sessions_held": ep.market_sessions_held,
                                              "review_completed": ep.review_completed}
                             for ep in state.episodes.values()}}

    candidate = SecurityBar(symbol, symbol, issuer, [80., 100.], 100., True, "", (.5, .1, .2, 2.))
    decision = step("decision", [candidate])
    order, = pending
    assert order.shares == 0
    decision["buy"] = {"security_id": order.security_id, "intended_dollars": money(order.intended_dollars)}
    pending[:] = [PendingOrder.from_dict(json.loads(json.dumps(order.to_dict())))]
    entry = step("entry")
    following = step("following")
    return {"reference_commit": revision, "reference_case": SOURCE_CASE,
            "fixture_sha256": hashlib.sha256(CASE.read_bytes()).hexdigest(),
            "decision": decision, "entry": entry, "following": following}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.legacy_checkout.resolve()), indent=2, sort_keys=True))
