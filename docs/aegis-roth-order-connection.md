# 5.72 · Exercise the Roth order connection in memory

## Scope

The simulator exercises the regular-session market DAY protocol on the
existing disposable PostgreSQL dispatcher. Keep the real and PAPER
connections unavailable. Do not change the Dell packages, broker access,
credentials, schedules, funding policy, incident handling or trading
authority. The old synthetic adapter remains usable for older fixtures.
The new peer is admitted only by the single-delivery dispatcher. The older
batch runner and cancel path cannot use it. Pin the simulated HTTP
protocol in the durable account binding. Reject switching peers or using
legacy raw receipt import on this binding, including after restart.
The older missing-final-buy comparison lacks a separate fee record. Keep
that comparison held without acquiring data for this protocol. The original
client ID remains available for a lookup with explicit fee evidence.
Omit the optional field on older bindings to preserve their exact bytes.

## One possible delivery

Build a complete HTTP/1.1 request in memory using the standard library, a
reserved invalid host and dummy authentication fields. The encoder cannot
connect. The test endpoint receives the complete bytes through a synchronous
in-process call. It cannot supply a URL, a key or request options. There is
no redirect, automatic retry, background delivery or cancellation. Use the
existing immutable command and client ID, exact USD notional for a buy,
nine-decimal share quantity for a sale, and no extended hours.

1. Look up the original client ID. Only a separate simulation record for
   this account and client can attest absence. No HTTP error, including a
   404 with an empty object, provides that proof. A pre-existing order
   takes the existing incident path.
2. Preserve the dispatcher’s durable possible-delivery marker before
   attempting a POST. After encoding, apply its final clock, writer and
   transaction proof for this exact command immediately before handoff.
   Preparation failure, operator stop, expired evidence or lost ownership
   must prevent delivery. Do not turn a failed proof into a transport error.
3. Accept one bounded, uncompressed, length-delimited HTTP/1.1 200 JSON
   response. Treat other statuses and lost responses as unconfirmed.
   Contradictory framing or order data cannot release a sibling. Keep only
   the existing bounded incident evidence. Reconcile by lookup after an
   attempt, including across restart. A subsequent miss cannot authorize
   another POST or clear a stop.
4. Decode the original order using the existing identity, amount, timing
   and cumulative fill rules. Require independent simulated fee evidence
   tied to the order and exact cumulative quantity even for a zero fee.
   Never infer a free purchase from a missing supplement. A positive buy
   fee remains outside the current ledger contract. A fill without fee
   evidence stays unresolved and must survive a cold restore. A known
   positive cumulative fee cannot disappear or decrease as quantity grows,
   even if the first partial fill had no timestamp. Recheck cumulative fees
   against the journal during recovery. Require a recorded handoff time
   for every possible delivery on an HTTP binding. Recheck balances and
   holdings separately before the next delivery.

## Qualification and remaining decisions

Exercise actual serialized requests and replies, partial fills, ambiguous
outcomes, conflicting evidence, stopped and expired handoffs, recovery and
a compound opening through defense and re-entry. Run with no network and
no external account. Test both required CI evidence and isolated imports.
An in-memory endpoint cannot demonstrate TLS, broker authorization, real
absence semantics, activity completeness, fee attribution or real execution
timing. Those require separate qualification before any reviewed owner
decision on activation.

Protocol references are Alpaca’s [order submission](https://docs.alpaca.markets/us/reference/postorder),
[client-ID lookup](https://docs.alpaca.markets/us/reference/getorderbyclientorderid)
and [authentication](https://docs.alpaca.markets/us/docs/authentication).
The simulated absence and fee records are local evidence, never claims about
the contents of those API responses.
