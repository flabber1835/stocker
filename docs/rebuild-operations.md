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

On each read-only opening check, use one fresh repeatable-read snapshot
and fetch approvals, source plans and receipt evidence in batches of up
to 32 trading days. Verify each plan, nonce, account, quiet receipt,
order and ownership claim as before. A pending or adverse dispute on any
earlier day blocks that day and subsequent sessions. Do not persist a
cache or trust a prior successful check. Posted funding keeps its independent
per-plan evidence lookup so mismatched session and request IDs still fail.

## Per-job resource use

Stage the existing inventory, capture, evening, recovery, opening and
monitor jobs with systemd memory and I/O accounting. Read CPU usage
directly from `usage_usec` in the service's cgroup v2 `cpu.stat` file.
Omit the obsolete `CPUAccounting` option from the unit templates.
After a job finishes, a short optional probe records one `rc1-usage` JSON line in
the user journal. Use `journalctl --user -g rc1-usage -o cat` to compare
durations, CPU microseconds, peak bytes and device read and write bytes
across runs. Journal retention remains a host setting.

The probe reads only its own service's cgroup and the manager's monotonic
activation timestamp. It does not load service settings, trading inputs
or database records. Device totals can differ from application bytes due
to caching and the storage stack. Shared PostgreSQL work runs outside the
batch cgroup. The probe's own startup can contribute to the totals.
Unavailable measurements are null. The service result is systemd's
assessment, which can include a skipped condition. Telemetry failure
cannot change a job's exit status or trigger retries.
