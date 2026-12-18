# Read the PAPER journal on the Dell

Use the private operating dashboard alongside the separate shadow report.
Run it in the isolated PAPER environment with only STOCKER_PAPER_DSN.
Set OPENING to the exchange date under review and REPORT to a private HTML
destination. No network broker binding, scheduler or planning DSN is needed.

```bash
umask 077
tmp=$(mktemp "${REPORT:?}.XXXXXXXX") || exit 1
python -B -m stocker_batch.rc1_operations "${OPENING:?}" > "$tmp"
status=$?
test -s "$tmp" && mv -- "$tmp" "$REPORT" || exit 1
exit "$status"
```

The dated view reports local binding presence, recorded preflights, order
status, quantities and fills. Include unknown outcomes from the entire
journal, even from other sessions, and exit nonzero on uncertainty. An
absent or unrecognized status also needs review. Verify the original client
order ID privately in the journal and use the existing lookup and recovery
procedure. Never infer rejection from a missing receipt. Recheck after
recovery. The page omits account identifiers and order keys.

This is a point-in-time database read. Absence of intents, terminal
receipts or an account binding says nothing about activity outside the
journal. This view cannot establish account reconciliation, timer health
or permission to trade. A refused journal must produce a blocked page.

Require a dedicated RC1 journal and reject a database containing the
simulator schema, including an empty one. A reserved, unused journal can
report an empty snapshot. The opening monitor verifies every due receipt
in its authorized range. When the latest verified opening in that range
was for sales only, report a supervised restart separately and alert the
operator. Keep the verified sales intact. A later verified ordinary
opening in the range clears that warning. Neither report authorizes a trade.
