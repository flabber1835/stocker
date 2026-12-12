"""Capture the pinned V5 engine's initial batch of entry intents."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

from capture_legacy_held_session import REFERENCE

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from formation_case import formation_case
from stocker_batch.paper_bootstrap import bootstrap_ranking


def capture(legacy: Path) -> dict:
    revision = subprocess.check_output(["git", "-C", str(legacy), "rev-parse", "HEAD"], text=True).strip()
    if revision != REFERENCE:
        raise ValueError(f"Expected legacy reference {REFERENCE}, got {revision}")
    subprocess.run(["git", "-C", str(legacy), "diff", "--quiet", "HEAD", "--", "sentinel", "shared"], check=True)
    sys.path[:0] = [str(legacy), str(legacy / "shared")]
    from sentinel.strategy import production_strategy
    from stock_strategy_shared.wealth_core import median5, v5
    from stock_strategy_shared.wealth_core.engine import Operation, SecurityBar, decide
    from stock_strategy_shared.wealth_core.marks import Mark, MarkStatus
    from stock_strategy_shared.wealth_core.state import PortfolioState

    prepared = formation_case()
    frame = bootstrap_ranking(prepared)
    _, identity = production_strategy()
    cfg = v5.config()
    bars, marks = [], {}
    for sid, security in frame.securities.items():
        signals = security.signals
        price = float(security.raw_close)
        scores = (signals.momentum, signals.recent, signals.volatility, signals.score) if signals else None
        bars.append(SecurityBar(sid, security.ticker, security.issuer_id, [price], price,
                                scores is not None, "" if scores else "INELIGIBLE", scores))
        marks[sid] = Mark(sid, MarkStatus.CURRENT, price)

    def admissions(initialized):
        state = PortfolioState.fresh(float(prepared.prior.cash), cfg.n_slots, entry_sizing_profile=v5.PROFILE)
        state.initialized = initialized
        state.median5 = median5.fresh()
        state.median5.update(formation_started=frame.formation_started,
                             rank_history=[list(day.order) for day in frame.previous])
        decision = decide(session=frame.session, state=state, bars=bars, marks=marks, cfg=cfg,
                          strategy_id=identity["strategy"], strategy_version=1)
        return [{"slot_id": op.slot_id, "security_id": op.security_id, "ticker": op.ticker,
                 "intended_dollars": format(op.detail["intended_dollars"], "g")}
                for op in decision.operations if op.operation == Operation.OPEN_SLOT_POSITION]

    return {"reference_commit": revision, "entries": admissions(False), "formed_entries": admissions(True)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", type=Path)
    print(json.dumps(capture(parser.parse_args().legacy_checkout.resolve()), indent=2))
