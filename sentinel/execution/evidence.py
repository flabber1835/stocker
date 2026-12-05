"""Pending read evidence; never financial authority or a broker mutation result."""
from __future__ import annotations

from typing import Literal

EvidenceReason = Literal["ACTIVITY_STREAM_INTERRUPTED", "CASH_AMOUNT_PENDING"]
REASONS = frozenset({"ACTIVITY_STREAM_INTERRUPTED", "CASH_AMOUNT_PENDING"})


class BrokerEvidencePending(RuntimeError):
    """A complete account observation can be attempted again under its original clock."""

    def __init__(self, reason: EvidenceReason, *, reference: str | None = None):
        if reason not in REASONS:
            raise ValueError("unsupported broker evidence wait")
        self.reason = reason
        self.reference = reference
        super().__init__(reason)


class OmittedFeeAmountPending(BrokerEvidencePending):
    """Complete native batch with untouched fee objects lacking the amount key.

    This is evidence, never permission to infer. Ordinary readers still see
    CASH_AMOUNT_PENDING; the owned PAPER reconciler may earn a separate basis.
    """

    def __init__(self, *, batch, events: tuple[dict, ...], trades: tuple[dict, ...]):
        self.batch = batch
        self.events = events
        self.trades = trades
        super().__init__("CASH_AMOUNT_PENDING", reference=events[0]["ref_id"])
