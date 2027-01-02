# 5.78 · A new stock after a cooldown at 55% exposure

## Decision

Compare two opt-in cases in the disarmed, paired daily simulator after
the [fixed BIL sale](aegis-roth-fixed-sale.md). Only a fresh synthetic
binding may select one. Neither changes existing bindings, holdings,
orders, real permissions or the installed release. No real policy has
been chosen.

An earlier arithmetic exercise refilled an exited slot one session later.
That is invalid for Wealth Core. A released slot cools for 21 sessions.
An initialized book can admit only one stock per close. Use the shadow
book's own admission at one twentieth of NAV, subject to available
stock exposure. Never infer an admission from cash or a position count.

A corrected fixture with 19 stocks lets the final cooldown expire at the
next eligible close after an idle session. With flat marks, BIL exceeded
45% by about $0.65 even though the gross $3,437.46 entry fit $3,455.25 of
settled funds. In the $95 BIL fill stress case there was only $19.09 of
cash for a gross $1,566.55 entry. These warrant separate outcomes.

## Conditions

Use a confirmed immediate predecessor at 55%, the same new exposure,
unchanged positive BIL shares and unchanged continuing stock shares.
Require exactly one new stock at zero starting quantity and the matching
entry in the validated decision book. No sales, exits, top-ups, activation,
pending transfers, debit commitments, unverified settlement or use of
same-day sale proceeds. Validate cash, settled funds and buying power
independently and require equality. Any discrepancy holds. Use the
existing compound, paired daily fee protocol with fixed-sale-v1 and
require the same journal, session and activity checks at handoff.
An unchanged session without an admission remains idle. The previous
55% check still governs mixed sales and purchases.

## Before sealing and on recovery

Store the chosen mode, shadow slot, receipt and original gross ceiling
with the plan. Validate the slot and receipt against the trusted projection
at construction. The journal binds them by plan fingerprint, without a
second copy of the shadow book. Reconstruct the original ceiling as the
lesser of one twentieth of the 55% stock target and remaining stock room
at exact starting NAV, rounded down to cents. Reject a mismatch even
when the available cash would mask it. Its sole new stock is identified by the line with a buy
and no initial shares. Keep the ordinary request identity based on the
complete sealed plan. Compute the maximum gross amount at the original
decision prices. Use the smaller of the approved capital and the exact
value of beginning positions plus cash. Subtract continuing stocks from
55% of that limit, and all retained positions from the whole limit. Cap
by both remainders, settled cash, buying power, and the original gross
budget. Round down to cents. Retain the $1 allowance and $2 minimum
gross. The existing rounding reserve for one order is zero.

* `settled-full-v1` holds before claiming if the full original budget
  cannot fit. This is the conservative comparison.
* `settled-cap-v1` reduces only the new stock to the calculated maximum.
  This can result in a very small position. There is no automatic later
  catch-up and no assumption that it is economically equivalent.

Exempt only the unchanged BIL shares from the 45% test on that entry.
The 55% stock limit and whole-account limit still apply. Require exact
recalculation from sealed inputs, an unchanged policy, continuity of
the prior archive and holdings, and fresh funding evidence. Check
at admission, before delivery, on lookup of the original signed-off
stage including its funding evidence and ordered request, and through a cold
restore. No exception in a stand-alone claim, non-compounding binding,
ordinary portfolio switch, or unpaired recovery. Uncertain orders retain
their identity and cannot be resubmitted without resolution.

## Qualification

Exercise the scheduled release of an older cooldown using the strategy's
cooldown and entry functions. Include an idle predecessor, partial
and final fills, fees, the next settled day, exact recovery, insufficient
cash, mixed trades, tampering, stale balances and the legacy hold.
Use temporary PostgreSQL, simulated orders and offline checks only.
