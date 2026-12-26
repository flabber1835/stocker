# Testudo first account rehearsal

The execution layer may compare a completed Testudo research close with
the separate, empty Alpaca PAPER account. This diagnostic produces an
in-memory estimate only. It creates no journal, approval, command, order
or trading authority. Historical reconstruction remains a simulation.
Nothing from the account enters the shadow book or Sentinel.

Use the dedicated PAPER binding and the independently retained account
UUID. Supply the adopted portfolio and Sentinel decision together with
the original decision market and independently saved shadow NAV. Compare
the issuer, ticker and raw close of each held or entering archive ID
against the dated market before account reads. Match the recalculated
shadow NAV exactly. The caller separately pins the BIL close for that
date and supplies reviewed asset UUIDs for every mark, including BIL.
After checking the account identity, use only PAPER GET endpoints. Require
the local and broker clocks to agree within two minutes, both after the
decision close and before the next XNYS opening. Check the next open
and close against the exchange calendar, including holidays and half days.

Check the active, unblocked USD account, no positions or open orders and
equal positive cash, equity and prior equity. Verify the symbol and UUID
of every active, tradable, fractionable US equity twice. Require matching
account observations around these reads. Independent observations cannot
prove absence of changes between requests. This is a current inventory
check for a first allocation, with no claim about earlier activity.

Scale from actual posted cash using the offline Testudo allocation.
Apply the existing fractional funding rules including purchase priority,
cash limits and one dollar of headroom per funded buy. A margin-enabled
account can only yield a clearly flagged cash-only illustration if power
covers posted cash. Such a result fails the ordinary buying-power check.
Never include margin in the budget. Reject other incompatible power,
stale sessions and changes to the inputs. Report observations privately
without account identifiers, authentication details or raw broker payloads.
