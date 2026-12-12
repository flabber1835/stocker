"""Record the pinned production window features and Wealth Core rankings."""

import argparse
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from capture_legacy_held_session import REFERENCE

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from ranking_window_cases import CASE, SOURCE_CASE, windows


def capture(legacy: Path) -> dict:
    revision = subprocess.check_output(["git", "-C", str(legacy), "rev-parse", "HEAD"], text=True).strip()
    if revision != REFERENCE:
        raise ValueError(f"Expected legacy reference {REFERENCE}, got {revision}")
    subprocess.run(["git", "-C", str(legacy), "diff", "--quiet", "HEAD", "--", "sentinel", "shared"], check=True)
    sys.path[:0] = [str(legacy), str(legacy / "shared")]

    from exchange_calendars import get_calendar
    from sentinel.strategy import production_strategy
    from stock_strategy_shared.wealth_core import median5, v5
    from stock_strategy_shared.wealth_core.engine import Operation, decide
    from stock_strategy_shared.wealth_core.feed import SecurityMeta, SecuritySeries
    from stock_strategy_shared.wealth_core.marks import Mark, MarkStatus
    from stock_strategy_shared.wealth_core.state import HoldingEpisode, PortfolioState
    from stock_strategy_shared.wealth_core.window_signals import feature

    _, identity = production_strategy()
    assert identity["market_input_policy"] == "CURRENT_WINDOW_V1"
    calendar = get_calendar("XNYS")
    results = []
    ranking = median5.fresh()
    ranking["rank_history"] = [[], [], [], []]
    for data, _ in windows():
        day = data["session"]
        index = calendar.sessions.get_loc(day)
        state = PortfolioState.fresh(99900., 20, entry_sizing_profile=v5.PROFILE)
        state.initialized = True
        state.median5 = ranking
        state.slots[0].occupied_by = "HELD"
        state.episodes[0] = HoldingEpisode("HELD", "HELD", "ISSUER-HELD", 0, "2026-09-14", "2026-09-15",
                                          100., 100., 1, 1, episode_peak_split_adjusted_close=100.)
        bars, marks = [], {}
        for sid, listing in data["securities"].items():
            if listing.get("cooling_down"):
                state.security_cooldowns[sid] = 5
            observed = listing["bars"]
            if not observed or observed[-1]["session"] != day:
                continue
            series = SecuritySeries(
                sid, listing["ticker"], listing["issuer_id"],
                session_indices=[calendar.sessions.get_loc(row["session"]) for row in observed],
                raw_closes=[float(row["raw_close"]) for row in observed],
                signal_closes=[row["signal_close"] for row in observed],
                volumes=[row["volume"] for row in observed],
            )
            meta = SecurityMeta(sid, listing["ticker"], category=listing["category"],
                                first_session=listing["first_session"], last_session=listing.get("last_session"))
            # Both implementations receive the same supplied issuer grouping at the admission boundary.
            bar = replace(feature(series, meta, index=index, session=day), issuer_id=listing["issuer_id"])
            bars.append(bar)
            marks[sid] = Mark(sid, MarkStatus.CURRENT, bar.raw_close)

        pre_close = deepcopy(ranking)
        decision = decide(session=day, state=state, bars=bars, marks=marks, cfg=v5.config(),
                          strategy_id=identity["strategy"], strategy_version=1)
        selection = next((order.security_id for order in decision.operations
                          if order.operation == Operation.OPEN_SLOT_POSITION), None)
        signals = {bar.security_id: [format(value, ".13g") for value in bar.certified_signals]
                   for bar in bars if bar.eligible}
        results.append({
            "session": day,
            "signals_sha256": hashlib.sha256(json.dumps(signals, sort_keys=True).encode()).hexdigest(),
            "formation_started": ranking["formation_started"],
            "durable_order": ranking["rank_history"][-1],
            "fresh_order": [row.security_id for row in median5.rank(decision.candidates, pre_close)],
            "selected": selection,
        })
    return {"reference_commit": revision, "reference_case": SOURCE_CASE,
            "fixture_sha256": hashlib.sha256(CASE.read_bytes()).hexdigest(), "sessions": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.legacy_checkout.resolve()), indent=2, sort_keys=True))
