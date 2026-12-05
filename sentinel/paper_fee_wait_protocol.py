"""Wire results for bounded PAPER preparation evidence waits."""

import json

EXIT_NATIVE_FEE_WAIT = 75
NATIVE_FEE_WAIT_MARKER = "SENTINEL_NATIVE_FEE_WAIT="
NATIVE_FEE_WAIT_SCHEMA = "sentinel.native-fee-posting-wait/1"


def native_fee_wait_record(decision_session: str) -> str:
    return NATIVE_FEE_WAIT_MARKER + json.dumps(
        {"schema": NATIVE_FEE_WAIT_SCHEMA, "decision_session": decision_session},
        sort_keys=True,
        separators=(",", ":"),
    )


# The original filename/marker/exit code remain wire-compatible with installed hosts.
EVIDENCE_WAIT_SCHEMA = "sentinel.paper-evidence-wait/1"
EVIDENCE_REASONS = frozenset({"ACTIVITY_STREAM_INTERRUPTED", "CASH_AMOUNT_PENDING"})
FEE_POSTING_REASON = "FEE_POSTING_PENDING"
WAIT_LABELS = {
    FEE_POSTING_REASON: "Waiting for the Alpaca fee to post",
    "CASH_AMOUNT_PENDING": "Waiting for the Alpaca cash amount",
    "ACTIVITY_STREAM_INTERRUPTED": "Waiting to replay Alpaca activity",
}


def preparation_wait_record(decision_session: str, reason: str) -> str:
    if reason not in EVIDENCE_REASONS:
        raise ValueError("unsupported preparation evidence wait")
    return NATIVE_FEE_WAIT_MARKER + json.dumps(
        {"schema": EVIDENCE_WAIT_SCHEMA, "decision_session": decision_session, "reason": reason},
        sort_keys=True, separators=(",", ":"))


def parse_wait_record(stdout: str, stderr: str, *, decision_session: str) -> str:
    """Accept one exact producer record; transport chatter cannot grant a wait."""
    if NATIVE_FEE_WAIT_MARKER in stderr or any(
            line.lstrip().startswith("REFUSED:") for line in stderr.splitlines()):
        raise ValueError("preparation wait contradicts stderr")
    if stdout.splitlines() == [native_fee_wait_record(decision_session)]:
        return FEE_POSTING_REASON
    for reason in sorted(EVIDENCE_REASONS):
        if stdout.splitlines() == [preparation_wait_record(decision_session, reason)]:
            return reason
    raise ValueError("preparation wait is not an exact versioned record")
