"""One completed historical session with simulated execution only."""

from dataclasses import dataclass
from uuid import UUID

import psycopg

from . import execution, postgres, v3_cycle, v3_feed, v3_posting
from .alpaca_data import MarketData
from .planning import PlanningRefused
from .rc1_signals import Window
from .sentinel_planning import DatedSignals
from .wealth_v3 import Market


@dataclass(frozen=True)
class Cycle:
    opening: dict
    close: dict


def replay(dsn: str, source: MarketData, account: UUID, prior_id: str, prior_digest: str,
           directory: dict[str, v3_feed.Listing], market: Market, signals: DatedSignals | Window, *,
           postings: tuple[v3_posting.Posting, ...] = (),
           movements: tuple[v3_posting.Movement, ...] = (),
           reviews: tuple[v3_feed.ReviewedDeal, ...] = (),
           distributions: v3_feed.DistributionReview | None = None,
           split_changes: tuple[v3_feed.SplitChange, ...] = (),
           renames: tuple[v3_feed.Rename, ...] = ()) -> Cycle:
    """Replay the morning before consulting close prices for the next plan."""
    session = market.session
    if not account or market.events or market.miss or signals.session != session:
        raise PlanningRefused("RC1_SESSION_INVALID", "Use one session and its prepared events")
    with psycopg.connect(dsn, autocommit=True) as db:
        actions = v3_posting.prepare(db, source, session, prior_id, prior_digest, directory, postings,
                                     movements=movements, reviews=reviews, renames=renames,
                                     distributions=distributions, split_changes=split_changes,
                                     expected_account=account)
        opening = execution.run_simulated_open(dsn, session, v3_digest=prior_digest)
        if opening.get("status") not in ("reconciled", "no_trade"):
            raise PlanningRefused("RC1_OPENING_UNRESOLVED", "Reconcile the saved opening before advancing")
        continuation = v3_cycle.Continuation(
            source="historical", action_account=account, prior_request_id=prior_id, prior_digest=prior_digest,
            market=market.model_copy(update={"events": actions}), signals=signals,
        )
        content = postgres.canonical_json(continuation.model_dump(mode="json"))
        result = v3_cycle.project(db, content)
        if result.get("status") != "projected":
            raise PlanningRefused("RC1_CLOSE_CONFLICT", "Review the existing closing projection")
        return Cycle(opening, result)
