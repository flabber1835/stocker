# Aegis Max • Disconnected IRA rehearsal

## Authority

Keep the current [PAPER deployment](aegis-max-paper.md) and all order and
journal paths unchanged. The operator has an Alpaca IRA. Its eligibility,
funding, position inventory, restrictions and permissions remain unverified.
These checks cannot authorize a broker action. Do not import credentials,
open a network connection, generate executable orders, touch a real journal
or signal the external monitor. No rehearsal result may enable trading.

## Funding exercise

Use only synthetic values. Rehearse cash formation with twenty equity slots
and the defensive BIL sleeve, portfolio switches, idle days, delayed posting,
missing permissions, uncertain submissions and incomplete evidence. Exercise
the existing fractional funding allocator under the unlevered, 1x constraint.
Check posted cash and buying power independently. Use exact decimal amounts.
Preserve per-purchase headroom and outstanding debits. Reject missing or
inconsistent figures. Require all intended gross budgets to be covered
before treating a group as fully funded. The rehearsal never submits even a
subset of a group.

Default to settled cash only. A separate hypothetical limited-margin case
requires independently confirmed reuse rights for the exact account and
confirmed proceeds already posted by the broker. Never assume buying power
is proof of settlement. Include neither pending transfers, expected sale
proceeds, unposted dividends nor borrowed funds. Hold on unknown orders,
missing or changed account identity, an unapproved account type, restricted
assets or conflicting evidence. An existing portfolio requires a separate
onboarding review. Each future real account needs a new isolated mandate,
credentials, capital limit and journal.

## Failure after a close or fill

Add a separate read-only recovery evidence tool. Reuse the existing full,
seal and split verification, including file identity and the final reread
of status. Keep scheduled-slot semantics and the installed sender unchanged.
The local diagnostic may inspect an out-of-slot verified manual backup.
Never turn that result into an acknowledgement for a scheduled slot.
Compare the checked point with independently supplied expected close and
completed opening dates and a UTC timestamp for the last reconciled event.
A backup started before that event cannot prove coverage, even if it finished
afterward. Require exact dates and refuse missing, corrupt or conflicting
evidence. An unknown broker outcome or a later broker event still requires
broker reconciliation. Local receipts do not prove continued NAS availability.
Emit dates, coverage status and coarse reasons only. Never print identifiers,
holdings or digests.

On the Dell the evening backup precedes the last two close retries. The
next scheduled backup follows the next market opening. Simulate host loss
after a late close and immediately after a fill. Detect uncovered windows
without overwriting existing evidence. A future independent upload after
each accepted late close and reconciled opening must preserve both current
scheduled receipts and share the existing single-writer exclusion.

## Operator checks

Run from the reviewed rebuild directory with the locked dependencies.

```sh
python -B -m tools.aegis_ira_rehearsal
node tools/aegis_recovery_point.mjs "$absoluteLocalBackupRoot" "$expectedClose" "$expectedOpening" "$lastEventUtc"
```

Use ISO exchange dates for the accepted close and last completed opening.
Supply the last independently reconciled event in UTC, including seconds
and Z, or UNKNOWN. Never derive these inputs from the backup being tested.
The recovery diagnostic examines the current local receipt set only.
Exit zero indicates matching evidence. Exit one requires investigation.
Use an isolated restore to establish that the bytes remain usable and
reconcile any later broker activity before trusting an account journal.

The funding examples are synthetic and use the existing rounding reserve
and fractional allocator. They assess the remaining gross group allowance
after other exposure has been accounted for. They do not calculate a whole
account exposure cap, approve a strategy, establish settlement or inspect
an actual IRA. A covered group has sufficient simulated capacity for all
legs. An idle example requests no buys. Any other result withholds the
entire group for this exercise.

## Required evidence before a separate live decision

* Independently confirm IRA ownership, exact account identity and subtype,
  active USD status, API and fractional eligibility for every intended asset
  including BIL, no conflicts with other automation and an agreed capital
  cap. Verify the actual limited-margin agreement before allowing any use
  of unsettled sales. Reconcile fees, transfers, obligations and restrictions.
* Keep deployment secrets out of the recovery kit. Provide independent
  broker access in a host outage. Prove hold persistence and recovery of
  submitted, partial, rejected and ambiguous outcomes by original ID.
* Require a restricted observation review and a separate execution design.
  The existing recurring PAPER authorization is specific to its account,
  journal, starting capital and first session. Do not repoint it.
* Complete clean-host restore and single-engine reboot tests, missed-close
  and missed-opening alert tests, and review uncovered intervals. The
  independent machine heartbeat does not certify trading health.

See [Alpaca's IRA Trading API overview](https://alpaca.markets/blog/alpaca-introduces-individual-retirement-accounts-for-trading-api-users/)
and [limited margin agreement](https://files.alpaca.markets/disclosures/library/SupplementalLimitedMarginAgreement.pdf).
These describe product capabilities. Eligibility and permissions of the
particular account still require independent evidence.
