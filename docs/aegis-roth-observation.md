# Release 5.6 — held Roth observation

The owner approved one separately reviewed live **read** on the Dell, following
the [held service](aegis-roth-support.md) and [disconnected rehearsal](aegis-ira-rehearsal.md).
This release has no execution authority. No funding, approval, orders, changes
to any broker setting, new account journal, scheduled observation, phone UI
change, market service change or PAPER retirement. No transition to trading
is available, including on success. A later live design requires independent
review and explicit approval. Never repoint PAPER.

## Windows boundary

Install an independent administrator-owned AegisMaxRoth56 package. Run only
on demand in a new limited AegisSvc batch task with no triggers. Check the
installed 5.4 engine and the identity, hold, version and freshness of the
running 5.5 service. Validate package integrity and task definitions before
use. Require the existing AegisSvc password only in a local Windows prompt.
Create the task disabled, start it once, require fresh matching evidence and
disable after use. Remove the temporary definition only after checking its
identity, idle state and fresh exit again. Leave any uncertain job disabled
for inspection. A retry can reuse only an identical, revision-pinned package.
The protected request expires for launch after 120 seconds. Refuse
collisions or ambiguous results. No new network
credentials. Use a fresh run tag and short-lived private, protected input
for an independently read account number. Only the operator confirms the
Roth designation and ownership by selecting their Roth statement or account
page. Preserve leading zeros. Never infer subtype from a key, balance or
multiplier. No copying the market secret, logging request data, entering
secrets in chat, reading PAPER settings, publishing results to a dashboard
or NAS, or changing existing schedules. Any retry requires operator action.

The worker checks the current boot, limited service identity and protected
files before using the existing Windows-protected 5.5 key pair through
private stdin. Keep the account number, credentials, private observations
and money out of arguments, environment, files of results and logs. Erase
the temporary protected input after use. Only disclose dated coarse results,
counts and fixed reason codes to the operator. Validate output before saving.
Leave an unknown or failed check blocked. A report can never authorize a trade.

## Model and execution boundary

Read the sealed, published 5.5 Shared selection, independently verify the
files, hold, deadline and matching live observation. Reject stale, incomplete
or changing evidence. Do not interrupt the collector, backups or heartbeat.
Use the 5.4 guest with fixed commands, an unprivileged identity, isolated
scratch, a clean environment and bounded pipes. Reuse the 5.5 transport.
Pass only pinned application modules to disposable guest scratch. All
private inputs and responses stay in memory. Validate a fresh matching
observation and sealed selection before replay, before observation, and
before returning results. Never take a long-running exclusive writer lock.
Rebuild the Shared generation with networking disabled and no account inputs.
Bind its date, lineage, target, main book, shadow NAV, dated marks and
instrument identities. Source BIL from the day's verified native catalog.
Keep the 5.4 image and 5.5 production files unchanged.

Only a separate execution-layer process may see the projection and private
Alpaca input together. Send only HTTPS GET to api.alpaca.markets with
certificate verification, no proxies, redirects, pagination, writes or retries.
Reuse one verified HTTPS connection sequentially within a single observation
or session read. Require a fully consumed, unambiguous body before the next
request. If the server explicitly closes a completed response, establish
a new connection only for the next distinct request in the sequence. A
dropped transport ends the run. Never retry, pipeline or share a connection
across accounts or runs. Bound the next socket timeout by the remaining
budget and close the connection on every exit.
Allow only /v2/account, /v2/account/configurations, /v2/positions, open orders
with limit 500, and individual /v2/assets lookups by canonical asset UUID.
Read the account first and match the independently entered account number
and a valid UUID before other requests. Pin both for this run. Verify any
returned type evidence, active unrestricted USD status, 1x limit, restrictions,
fees, transfers, fractional settings, positions and open orders. Require empty
positions and open orders for cash formation. A full order page is incomplete.
Match every intended active US equity and BIL by symbol and UUID, trading and
fractionality. Recheck the account, restrictions and empty inventory before
accepting the illustration. Bound time and response sizes. Reject mismatches,
ambiguous fields, duplicate keys and malformed responses without returning
untrusted text. Share the same strict response checks with the session
reader, with separate endpoint lists and byte ceilings. Require a fresh
HTTP Date within 30 seconds, exactly one bounded length or complete
chunked framing, and no range, link, trailer or continuation evidence.
Reject an ambiguous header or incomplete message, including a syntactically
valid JSON prefix. Sequential reads do not establish a broker lock.

For the illustration only, take the smaller of nonnegative cash and buying
power, rounded down to cents. Use Decimal arithmetic and the existing Max
fractional first-opening allocator with headroom, rounding reserve, whole
group funding checks, the defensive sleeve and unused Core cash. Reject
missing identities, unsafe projections and partial groups. No executable
orders, IDs for orders, submissions, or use of unsettled proceeds. Report
settlement, limited-margin agreement and live capital limit as unverified.
Even an otherwise successful illustration remains held. Unknown broker
outcomes require separate reconciliation. Keep verification of the first
independent market close, recovery and notification delivery separate.

## Qualification

Use offline synthetic responses in CI, with identity and authority failure
tests, stale generations, funding and Windows task lifecycle cases. Verify
the exact reviewed merge tree, execute the held installer, compare fresh
service and prior task state and confirm that only the limited report was
returned. No credentials in tests or CI. The [Trading account](https://docs.alpaca.markets/us/reference/getaccount-1),
[configuration](https://docs.alpaca.markets/us/reference/getaccountconfig-1)
and [fractional trading](https://docs.alpaca.markets/us/docs/fractional-trading)
references define the observed fields. The separate [limited margin agreement](https://files.alpaca.markets/disclosures/library/SupplementalLimitedMarginAgreement.pdf)
requires independent confirmation before relying on any proceeds.
