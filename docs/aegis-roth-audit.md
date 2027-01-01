# Held Roth reliability review

This work extends the read-only [Roth support](aegis-roth-support.md) and
[reader](aegis-roth-reader.md). It grants no execution authority. Rehearsal
outcomes and account evidence must never change the market model. Old restore
points remain immutable. Authorize a future live adapter separately.

## Display and account checks

* A session identity contradiction is a persistent operator incident. The
  restricted reader exits 61 with no account output. Windows retains the hold
  and no future read can proceed until separately reviewed. Other invalid
  input exits 59. An expected missing baseline can return unavailable.
* Separate market-data health from account freshness. Keep private reasons,
  amounts and portfolio details off external monitors. The owner sees whether
  the active generation has a model, account observation and fresh market
  evidence. Do not infer account readiness from HTTP liveness.
* Show the account session date and regular-close or intraday status separately
  from the model date. Round to whole dollars for the five drums. A sub-dollar
  result rounded to zero must not be announced as an exact flat day.
  Only an active spin can defer a timed refresh, always bounded by the
  original expiry. Clear data and audio on hide and coalesce return events.
* Company labels may come only from the held public directory for the same
  close and asset identity. Continue to link by symbol. Omit the label if
  input is missing, stale, malformed or ambiguous.

## Collector inputs and capacity

Use an optional, canonical `issuer-reference.json` under the administrator-owned
support directory only when collecting a genuine new day. Reject links, empty
files and caches above 10 MiB. Never send it on an access probe. Accept an
optional fourth result object `labels.json` up to 2 MiB in addition to all
three native day files. It is display-only. The projected identity must match
the ticker and UUID before use. No issuer label participates in strategy or
account evidence.

## Transport, integrity and scheduling

Keep the bounded synchronous interface for small requests. For large Shared
sets, stream from verified regular files through the same isolated WSL stdin
protocol using one short-lived Node worker. Never put credentials in an
intermediate file. A single reply, attachment or object still has the previous
384 MiB ceiling. A request may carry up to 2 GiB of cumulative content and
5,000 objects. Verify the exact hash of each object while sending and require
all checks before trusting the response. Avoid a second copy of historical
data on the way out. Advance returns only the verified new day and manifest
with their two proofs. Keep the validated prefix. For a new seed, use bounded slices of a
sorted inventory from the private guest. Require each slice to match the
same generation and inventory fingerprint. Check the staged whole from
the host with isolated restore before selecting a multi-slice seed.
Never commit or publish a partial seed.
Reconstruct the exact complete inventory and recheck it on disk before
selection. Keep detached and NAS restore independent. Budget Market and NAS
work against one remaining elapsed-time allowance, with the watchdog on the
host as a final bound.

Check market objects individually instead of retaining the whole data set
for a heartbeat. For an unchanged generation use a metadata scan with
periodic full content verification. A new generation or missing proof
requires a full scrub. Never use a fast health check to qualify a restore.
Display and alert on capacity risk independently of timing. Report the NAS
readback time, collector warning counts, capacity, model readiness and session
reader separately in the authenticated view. The private monitor file must
match the exact status nonce. Existing heartbeat success is withheld on a
durable identity hold, above 70 percent of archive capacity, or after 20
minutes without matching model evidence or a successful scheduled reader
observation after enrollment. The enrollment marker must remain present once
observed. A valid unavailable observation for a missing baseline, price history
or cash-flow evidence is displayed as unavailable. It is never a fresh profit
or loss. During upgrade and close transitions allow model and reader startup
time per boot and generation. No personal information leaves on the ping.

## Recovery baseline

A valid cold replay is verified by its immutable epoch and session history.
The number of retained helpers varies at monthly launches. Validate actual
retained identities against the configured exchange calendar, 60 voting
helpers, the main book and the helpers that are still warming up. Propagate
that count through image, boot and selection checks. A current 63-book proof
continues to work. Never accept an arbitrary total as sufficient evidence.

For an independent restore, compare the full validated result to the
selected result by field name, value and type. A paged seed reads a sorted
receipt while the guest constructs the same fields in calculation order.
Object key order carries no economic information across those two producers.
Keep exact bytes for the selection, seals, archive objects, page sequence
and hashes. A missing, additional or unequal field blocks selection.
