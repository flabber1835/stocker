# Carrying posted dividends in the offline Roth simulation

## Decision

An opt-in `income_policy="verified-div-v1"` belongs only to the paired
net-accrual simulator. Start it with a new binding. Preserve the bytes and
cash rules of existing archives. The policy covers ordinary, fully matched
USD dividends only. Withholding, corrections, unexplained cash, missing
history, unsupported actions and ambiguous ownership still hold. There is
no new account access, scheduler, order transport or trading authority.

## The boundary between sessions

Require a verified close even on days without a payment. Before the timed
opening read, compare the confirmed predecessor and a separate fenced
restore with the same independently pinned archive. Verify the fee statement,
the separately committed projection of dividend terms, two independent
calendar-complete income histories and both account and activity sweeps
using the posted-close checks. Reject revised history. Require cleared
transfers and the existing proof of zero remaining accrual. On active
simulator admission persist the paired reader's transfer stop before
returning. A subsequent clean read cannot erase that stop. Standalone
comparison and the cold copy remain read-only. A caller cannot
supply a ready-made receipt, augmented statement or credit amount.

Save one bounded daily record on the next opening's first statement. It
contains the predecessor and projection digests, fee-only statement hash,
terms for that day, both canonical sets of original dividend rows, timestamps,
checked balances and activity identities. Empty dates are explicit in each
acquisition. Only session deltas need storage because non-session pages
must be empty. Keep the two observations distinct. The existing statement
hash covers the augmented record. Publishing a new checkpoint must match
the exact predecessor. Historical acquisition still depends on the trusted
archive and independent anchor. A rehashed file alone cannot establish it.

Rebuild entitlements once per session from pre-sale positions, including
positions sold on the ex-date. Reconcile all terms, balances and payments
through the existing income rules. Credit only the newly verified day's
amount once, after all prior trades and fees. Cash and buying power must move
together. Preserve holdings, fresh evidence, independent settlement,
capital limits and proceeds checks. Do not add dividend cash to trade fills,
the first opening, a second leg, quiet claims or generic recovery. Check
overlapping postings by exact identity and contents and reject reused
activity IDs across fees, fills and income.

## Recovery and limits

During a transactional restore reconstruct the claims, then recheck the
economic history, issuance, delivery times and settlement against the
restored deliveries before accepting an exact recapture. Any mismatch
aborts the restore. Keep the restored ledger permanently fenced. Retain
the existing bounds on calendar days, events, activity coverage and archive
size. Rollover, independent production evidence and LIVE decisions remain
separate work.
