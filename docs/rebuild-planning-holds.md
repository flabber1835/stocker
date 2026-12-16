# Honor planning disputes during approval and each supervised leg

The planning and PAPER journals are separate authorities for holds. Reject an
unconfirmed or retired planning dispute through the opening session even when
the plan digest still matches. Read the hold again under the planning dispute
lock before committing approval, and before each supervised sale, purchase
or quiet receipt. Hold that lock through the operation. Use a fresh committed
view after lock acquisition, never a snapshot taken while waiting. Acquire
planning before the existing PAPER dispute locks, release between legs and
reject a PAPER database used as a planning source.

Only lookup recovery with an expired submission deadline can omit this check.
Verification and recovery must remain available during a dispute. No authority
to dispatch is granted by matching a digest or by already holding an approval.
