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
