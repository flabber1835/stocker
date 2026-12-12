"""Capture the Median-5 selection and issuer veto from the pinned V5 engine."""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from capture_legacy_held_session import REFERENCE

CASE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "v5-ranking.json"
SOURCE_CASE = "tests/median5/test_components.py::test_rank_history_precedes_freshness_and_vacancy"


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
    from stock_strategy_shared.wealth_core.state import HoldingEpisode, PortfolioState

    _, identity = production_strategy()
    raw = CASE.read_bytes()
    case = json.loads(raw)

    def run(history, cooldown=()):
        state = PortfolioState.fresh(99900., 20, entry_sizing_profile=v5.PROFILE)
        state.initialized = True
        state.median5 = median5.fresh()
        state.median5.update(formation_started=case["formation_started"], rank_history=history)
        state.security_cooldowns = {sid: 5 for sid in cooldown}
        state.slots[0].occupied_by = "H"
        state.episodes[0] = HoldingEpisode("H", "HLD", case["held_issuers"]["HLD"], 0, "2026-11-18", "2026-11-19",
                                          100., 100., 1, 1, episode_peak_split_adjusted_close=100.)
        bars, marks = [], {}
        for sid, item in case["securities"].items():
            signals = item.get("signals")
            price = float(item["raw_close"])
            certified = tuple(signals[key] for key in ("momentum", "recent", "volatility", "score")) if signals else None
            bars.append(SecurityBar(sid, item["ticker"], item["issuer_id"], [price], price, signals is not None,
                                    "" if signals else "MEDIAN5_INELIGIBLE", certified))
            marks[sid] = Mark(sid, MarkStatus.CURRENT, price)
        previous = deepcopy(state.median5)
        result = decide(session=case["session"], state=state, bars=bars, marks=marks, cfg=v5.config(),
                        strategy_id=identity["strategy"], strategy_version=1)
        selected = next((op.security_id for op in result.operations if op.operation == Operation.OPEN_SLOT_POSITION), None)
        return {"durable_order": state.median5["rank_history"][-1],
                "fresh_order": [row.security_id for row in median5.rank(result.candidates, previous)],
                "rejected": [[row["security_id"], row["reason"]] for row in result.admission_rejections],
                "selected": selected}

    return {"reference_commit": revision, "reference_case": SOURCE_CASE, "fixture_sha256": hashlib.sha256(raw).hexdigest(),
            "issuer": run([day["order"] for day in case["previous"]]),
            "history": run([list("CBAD") for _ in case["previous"]]),
            "cooldown": run([day["order"] for day in case["previous"]], ("C",))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.legacy_checkout.resolve()), indent=2, sort_keys=True))
