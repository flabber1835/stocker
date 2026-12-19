# Move an existing PAPER account to the rebuild

An account handover is a one-time, supervised execution decision at the
first opening after an independently verified formation. Wealth Core,
Sentinel, the formation, and the simulator retain their existing inputs.
Never import legacy strategy state, approvals, commands or fills. Use a
fresh dedicated RC1 execution journal and a separately confirmed account.
No scheduled job may initiate this operation.

## One target calculation

Use [the ordinary exposure transition](rebuild-trading-day.md#sizing-a-simulated-change-of-sentinel-exposure)
even when the exposure percentage is unchanged. The prior close sets the
strategy weights. Posted cash and every verified long position marked at
the same raw opening minute set the account equity. The handover must
identify the exact set of held securities outside the shadow holdings and
the Treasury sleeve. This includes any planned entrant already owned.
By default that set must be empty. Missing or excess identities block
the calculation.

Compute one difference per security. Keep an aligned quantity, trim only
the excess, add only the shortfall, and propose the exact full balance
for a verified holding with zero target. The same rules apply to the
Treasury sleeve. Retain fractional shares to the existing nine places
and round buy amounts down to cents. An exit contributes to marked
equity. Only actually posted money can fund an order. Retain existing
issuer checks, sale ordering, purchase caps and reconciliation.

This calculation has no broker, approval or scheduling authority. The
ordinary cash-only formation and ordinary simulator checks remain in
force. Separate account evidence and operating checks are required before
using it in a PAPER preview.
