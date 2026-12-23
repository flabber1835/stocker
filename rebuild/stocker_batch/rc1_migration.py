"""Independent evidence for a single supervised takeover of a PAPER account."""

from datetime import datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from . import postgres, rc1_issuer_cache, v3_broker
from .alpaca_paper import ClosingEquity, PaperReadBlocked
from .planning import Contract, PlanningRefused, Positive, Session, ShadowCash, adjacent_sessions, closing_calendar
from .planning import decimal_text
from .v3_allocation import BILL

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Position(Contract):
    asset_id: UUID
    shares: Positive


class Inventory(Contract):
    mode: Literal["rehearsal", "handover"]
    close: Session
    paper: UUID
    shadow: UUID
    bill: UUID
    formation_sha256: Digest
    activity_sha256: Digest
    cash: ShadowCash
    prior_equity: ClosingEquity
    positions: dict[str, Position] = Field(min_length=1, max_length=21)

    def confirm(self, plan, account):
        """Compare independent evidence before any differences can be calculated."""
        pins = {self.paper, self.shadow, self.bill}
        if (len(pins) != 3 or not all(key.int for key in pins)
                or account.recover_from or account.reduce_only or account.cash_review
                or self.paper != account.account or self.bill != account.assets.get(BILL)
                or plan.get("action_account") != str(self.shadow) or plan.get("source") != "historical"
                or plan.get("close_session") != str(self.close) or plan.get("target_session") != str(account.session)
                or not plan.get("resize_snapshot") or plan.get("action_parent") or plan.get("deferred")
                or (plan.get("formation") or {}).get("sha256") != self.formation_sha256
                or self.cash != account.cash or self.prior_equity != account.prior_equity
                or self.positions.keys() != account.balances.keys() or len(self.positions.keys() - {BILL}) > 20
                or any(not p.asset_id.int or account.assets.get(name) != p.asset_id or account.balances[name] != p.shares
                       for name, p in self.positions.items())
                or len(set(account.assets.values())) != len(account.assets)
                or account.quotes.keys() != account.assets.keys()):
            raise PlanningRefused("RC1_MIGRATION_MISMATCH", "Verify the complete statement and formation")

    def confirm_exits(self, plan, proposal):
        """Every inherited stock outside the plan must leave in one exact full sale."""
        for name in self.positions.keys() - set(plan["action_tickers"].values()) - {BILL}:
            position = self.positions[name]
            shares = decimal_text(position.shares)
            expected = dict(symbol=name, asset_id=str(position.asset_id), starting_shares=shares,
                            shares=shares, retain="0")
            if (name in proposal["ownership"]
                    or [leg for leg in proposal["legs"] if leg["symbol"] == name] != [expected]):
                raise PlanningRefused("RC1_MIGRATION_MISMATCH", "Require a full exit for each outside holding")

    def history(self, client, session):
        if client.account_id != self.paper or session != adjacent_sessions(closing_calendar(self.close), self.close)[1]:
            raise PaperReadBlocked("RC1_MIGRATION_HISTORY")
        rows, _ = v3_broker.activity_history(client, self.close)
        if sha256(postgres.canonical_json(rows)).hexdigest() != self.activity_sha256:
            raise PaperReadBlocked("RC1_MIGRATION_HISTORY")
        for offset in range(1, (session - self.close).days):
            if v3_broker.activity_history(client, self.close + timedelta(days=offset))[1]:
                raise PaperReadBlocked("RC1_MIGRATION_HISTORY")

    def released(self, digest):
        """Require an independent operator release for this exact reviewed proposal."""
        captures = Path(os.getenv("STOCKER_RC1_DIRECTORY", ""))
        blocked = PaperReadBlocked("RC1_MIGRATION_NOT_RELEASED")
        if (self.mode != "handover" or not captures.is_absolute() or captures.name != "captures"
                or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise blocked
        try:
            rc1_issuer_cache._directory(captures.parent)
            _, release = rc1_issuer_cache._private_json(captures.parent / "migration-release.json", 1024)
        except (OSError, ValueError, RuntimeError):
            raise blocked from None
        if release == dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_V1", preview_digest=digest):
            return None
        stamp = release.get("start_utc") if isinstance(release, dict) else None
        if (not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp)
                or release != dict(mode="RC1_LEGACY_STOPPED_AND_RECONCILED_LATE_V2",
                                   preview_digest=digest, start_utc=stamp)):
            raise blocked
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            raise blocked from None
