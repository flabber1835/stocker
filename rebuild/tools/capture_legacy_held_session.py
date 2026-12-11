"""Capture the held-session witness from a separate legacy-paper-v1 checkout."""

import argparse
from dataclasses import asdict
from datetime import date
from decimal import Decimal, ROUND_DOWN
import hashlib
import json
from pathlib import Path
import subprocess
import sys

REFERENCE = "1b965da16d7e4b2b40288bfec0593ab741c7b21b"


def capture(legacy: Path, fixture: Path) -> dict:
    revision = subprocess.check_output(["git", "-C", str(legacy), "rev-parse", "HEAD"], text=True).strip()
    if revision != REFERENCE:
        raise ValueError(f"Expected legacy reference {REFERENCE}, got {revision}")
    subprocess.run(["git", "-C", str(legacy), "diff", "--quiet", "HEAD", "--",
                    "sentinel", "shared", "docs/sentinel-handoff"], check=True)
    sys.path[:0] = [str(legacy), str(legacy / "shared")]

    from sentinel.controller.machine import Controller
    from sentinel.core.decision import _shadow_weights, shadow_target
    from sentinel.core.history import CurrentWindowProof
    from sentinel.core.input_domains import _vendor
    from sentinel.core.kernel import advance_session
    from sentinel.core.session import PublishedSession, SessionState
    from sentinel.core.window_material import Signal, WindowFeatures
    from sentinel.feed import calendar
    from sentinel.feed.rolling_contract import CanonicalBar
    from sentinel.strategy import production_strategy
    from stock_strategy_shared.wealth_core.feed import SecurityMeta, SecuritySeries
    from stock_strategy_shared.wealth_core.state import HoldingEpisode, PortfolioState

    payload = fixture.read_bytes()
    case = json.loads(payload)
    snapshot, starting = case["snapshot"], case["prior"]
    session, previous = snapshot["session"], starting["session"]
    oldest = max(holding["sessions_held"] for holding in starting["positions"].values())
    session_count = max(300, oldest + 3)
    history_axis = calendar.previous_sessions(session, session_count)
    if len(history_axis) < session_count:
        raise ValueError("Legacy exchange calendar does not cover the starting state")
    axis = history_axis[-300:]
    if axis[-2:] != [previous, session]:
        raise ValueError("Reference input does not describe adjacent exchange sessions")
    previous_index = len(axis) - 2

    config, identity = production_strategy()
    prior = SessionState.fresh(starting_cash=float(starting["cash"]),
                               controller=Controller(config), strategy_identity=identity)
    prior.last_processed_session = previous
    prior.data_version = 1
    prior.shadow_peak_nav = float(starting["peak_nav"])
    prior.controller["last_session"] = previous
    prior.median5["last_session"] = previous
    prior.owned_impairment["last_session"] = previous
    prior.feed.update(session_index=previous_index, seen_sessions={previous: previous_index})
    portfolio = PortfolioState.from_dict(prior.wealth_core)
    portfolio.session_index = previous_index
    portfolio.median5["formation_started"] = True
    portfolio.median5["last_index"] = previous_index
    bars, metadata, histories, signals, anchors = [], {}, {}, [], {}
    for slot, (security, holding) in enumerate(sorted(starting["positions"].items())):
        ticker = security
        meta = SecurityMeta(security, ticker, "Domestic Common Stock",
                            permaticker=security, first_session=history_axis[0])
        metadata[security] = meta
        issuer = meta.issuer_key()[0]
        age = holding["sessions_held"]
        peak, shares = float(holding["peak_signal_close"]), float(holding["shares"])
        portfolio.slots[slot].occupied_by = security
        portfolio.episodes[slot] = HoldingEpisode(
            security, ticker, issuer, slot, history_axis[-3-age], history_axis[-2-age],
            peak, peak, shares, shares, episode_peak_split_adjusted_close=peak,
            market_sessions_held=age, review_completed=holding["review_completed"],
        )
        history_bar = CanonicalBar(
            security_id=security, session=previous, ticker=ticker, close_signal=peak,
            close_unadjusted=peak, open_unadjusted=peak, volume=1000000,
            split_ratio=1, dividend_per_share=0,
        )
        histories[security] = (history_bar,)
        anchor = _vendor(history_bar)
        anchors[security] = anchor
        series = SecuritySeries(security, ticker, issuer)
        series.append(anchor, previous_index, published_signal=True)
        prior.feed["series"][security] = asdict(series)
        prior.last_known[security] = peak
        closing = snapshot["closes"][security]
        raw, signal = float(closing["raw"]), float(closing["signal"])
        bars.append(_vendor(history_bar.model_copy(update={
            "session": date.fromisoformat(session), "close_signal": signal,
            "close_unadjusted": raw, "open_unadjusted": peak,
        })))
        signals.append(Signal(security_id=security, ticker=ticker, issuer_id=issuer,
                              closes=(signal,), raw_close=raw, eligible=False,
                              eligibility_reason="INSUFFICIENT_HISTORY", certified_signals=None))
    prior.wealth_core = portfolio.to_dict()
    features = WindowFeatures(snapshot_sha256=hashlib.sha256(payload).hexdigest(),
                              prior_state_sha256=prior.state_hash, publication_version=2,
                              sessions=tuple(axis), signals=tuple(signals), histories=histories)
    proof = CurrentWindowProof(
        prior_version=1, publication_version=2, prior_session=previous, session=session,
        prior_state_sha256=prior.state_hash, snapshot_sha256=features.snapshot_sha256,
        features_sha256=features.sha256, protected_economics_sha256=prior.state_hash,
    )
    spy_sessions = axis[-253:]
    published = PublishedSession(
        session=session, data_version=2, bars=bars, meta=metadata, sectors={},
        spy_closeadj=tuple(100.0 + index for index in range(len(spy_sessions))),
        spy_sessions=spy_sessions, spy_expected_sessions=spy_sessions,
        signal_basis_anchors=anchors, history_proof=proof.model_dump(mode="json", by_alias=True),
        window_features=features.model_dump(mode="json", by_alias=True),
    )
    state = advance_session(prior, published, controller_config=config, strategy_identity=identity)
    target = shadow_target(state)
    cash = state.wealth_core["cash"]
    holdings = {
        row["security_id"]: {
            "shares": money(row["current_shares"]),
            "peak_signal_close": money(row["episode_peak_split_adjusted_close"]),
            "sessions_held": row["market_sessions_held"],
        }
        for row in state.wealth_core["episodes"].values()
    }
    marks = {security: Decimal(prices["raw"]) for security, prices in snapshot["closes"].items()}
    weights = {
        security: weight.quantize(Decimal("0.000000000001"), rounding=ROUND_DOWN)
        for security, weight in _shadow_weights(state, target, marks).items()
    }
    return {
        "reference_commit": revision,
        "reference_strategy": identity["strategy"],
        "fixture_sha256": hashlib.sha256(payload).hexdigest(),
        "plan": {
            "close_session": session,
            "target_session": calendar.next_session(session),
            "shadow_cash": money(cash),
            "shadow_nav": money(state.last_evidence["wealth_core"]["estimated_equity"]),
            "holdings": holdings,
            "target_core_exposure": money(state.last_decision["target_core_exposure"]),
            "target_weights": {security: f"{weight:.12f}" for security, weight in weights.items()},
            "cash_weight": f"{1 - sum(weights.values(), Decimal(0)):.12f}",
            "exits": {security: money(sum(shares)) for security, shares in target.pending_close_shares.items()},
        },
    }


def money(value):
    return format(Decimal(str(value)).normalize(), "f")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", type=Path)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    print(json.dumps(capture(args.legacy_checkout.resolve(), args.fixture), indent=2, sort_keys=True))
