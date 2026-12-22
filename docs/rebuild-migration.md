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
that same verified raw close set the account equity for new handovers.
Recheck the [price evidence](rebuild-paper-inputs.md) at review and opening.
The handover must
identify the exact set of held securities outside the shadow holdings and
the Treasury sleeve. This includes any planned entrant already owned.
By default that set must be empty. Missing or excess identities block
the calculation.

### Inherited stocks outside the ranking history

An inherited long position can have a verified identity and closing
price without enough continuous history to rank. At formation, retain
separate closing marks for these stocks from the same sealed input.
Require a unique active listing, eligible classification, no conflicting
identifier evidence, a screened close for the exact session and positive
volume. Bind the marks to the initial capture. Exclude them from ranking,
the shadow book, continuing panels and recovery. Replaying an existing
publication must preserve its bytes. An older publication without these
marks still blocks an unpriced exit.

Only a reviewed migration inventory can use such a mark, for an asset
absent from both the strategy and the ordinary panel. Match the broker
UUID and ticker, require the usual issuer review, value the position at
the raw close and require exactly one sale of the entire verified balance
with zero retained shares. Refuse substitutions for invalid panel rows.
Keep the existing checks for cash, activity, live positions, approvals
and exclusive submission authority.

Compute one difference per security. Keep an aligned quantity, trim only
the excess, add only the shortfall, and propose the exact full balance
for a verified holding with zero target. The same rules apply to the
Treasury sleeve. Retain fractional shares to the existing nine places
and round buy amounts down to cents. An exit contributes to marked
equity. Only actually posted money can fund an order. Retain existing
issuer checks, sale ordering, purchase caps and reconciliation.

## Separate supervised opening

Keep the [reviewed inventory](rebuild-migration-inventory.md) and a
[no-order preview](rebuild-migration-preview.md) separate from permission
to submit. An ordinary cash start retains its existing requirements.
For a real change of owner, stop legacy submission and verify its
restart paths are disabled first. Resolve every open order and uncertain
legacy outcome. Bind the independently verified PAPER identity only
to the exclusive new owner. Preserve the former journal for reference.

After separate approval, prepare a new observed preview in `handover`
mode with the current session's data and the final statement. Recheck
the entire comparison before recording the separate private release.
Use the existing [supervised approval and opening](rebuild-paper-check.md)
in the permitted opening window. Review the new digest for both steps.
Only a new journal or an exact unfinished attempt at this first opening
is eligible. Repeat the prior activity and price checks under the lock.
Recheck the release before dispatch and at each submission. Apply the
[opening budget](rebuild-opening-budget.md) to the supervised opening.

Preserve the original command identity across a restart. An unresolved
order requires lookup. Never reissue it from a fresh handover. Recheck
the completed prefix and require a receipt even for a quiet opening.
An interrupted migration with unresolved work cannot start automation.
Remove the release after verification. Ordinary reconciliation,
backup verification and [separate authorization](rebuild-automatic-paper.md)
govern subsequent days. A release file is never a substitute for
physically disabling legacy submission.

### Atomic first approval

The account binding and its first reviewed approval commit together. A
binding without that pair is inconsistent even if the account ID matches.
Do not adopt it, including for an ordinary cash-only start. A journal
reserved without an account binding is still empty. A later ordinary
approval requires an existing matched plan and approval for the bound
account. Under the journal and planning locks, check the session
deadline again immediately before committing a new handover approval.
If review or lock acquisition consumed the window, roll back the complete
transaction. An exact reread still requires the original account and release.
