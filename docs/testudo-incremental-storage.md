# Testudo incremental storage proposal

Accumulate every local recovery generation. There is no age or count
limit and no automatic local deletion while NAS transfer is absent.
The incremental layout and NAS verification below are future work.
No automatic restore or trading change is authorized.

## What must survive

1. Store the immutable epoch once. Include its release and rules, complete
   initial strategy state, identities, historical evidence references,
   approval and comparison digests. Keep independently observed history
   distinct from reconstructed portions and preserve all limitations.
2. Append each day's observed listings, dated FIGI answers, identities and
   rights, raw and adjusted prices, action observations, corrections and
   signed review evidence. Collect even when trading is blocked. New
   evidence supersedes older versions without editing them in place.
3. Preserve the strategy journal and restart checkpoint. Include the
   rolling price history, controller, stops, open claims, cooldowns,
   pending decisions and the immutable references required to verify them.
4. Separately protect the future execution journal, including intent IDs,
   approval evidence, attempts, uncertain outcomes, fills, cash movements,
   fees, outstanding obligations and reconciliations. Never regenerate
   transactions from market replay. Exclude keys and trading authority.

## Local operation and eventual NAS transfer

Write each immutable object once under its content hash. Each complete
daily manifest identifies the epoch, verified checkpoint and all required
objects through its exchange date. It must be possible to recover from
that manifest without retrieving a chain of earlier daily manifests.
Retain an independent trusted pin. Seal only after durable local writes
and byte verification. Preserve each failed or incomplete observation.

After close the future transfer job sends only missing objects over the
private connection and publishes the new manifest last. A successful
upload alone is insufficient. Independently read and validate the NAS
manifest and the hash and length of every required object. Persist that
acknowledgement locally. Retry idempotently after interruptions. Storage
warnings continue while the NAS is unavailable. Network access to the NAS
must never be an opening prerequisite.

Only after separate owner approval, a complete independently verified NAS
chain and a successful local offline drill may pruning be considered.
Keep the working
database and inputs, all untransferred objects, the last verified complete
local recovery set needed for a disconnected drill, and objects pinned
by an unfinished write, review or recovery. Prune only unreferenced local
objects with independently verified remote copies. Retiring a manifest
must never remove an object referenced by any remaining recovery set.
If the NAS is unavailable for days, retain every unacknowledged object
and report space consumption. Do not delete evidence to free space.

## Recovery and migration

Require an explicit owner decision before restoring a host or authorizing
trading again. For disaster recovery the owner manually copies the selected
manifest and required objects back to a new installation. Use a local,
network-independent blank-host drill with the same restore code. Verify
every referenced object and replay consecutive eligible closes. Missing
point-in-time evidence stays visible. Reconcile the actual account from
the last verified ledger entry and resolve uncertain orders before any
new authorization. A strategy replay cannot establish a historical fill.
Keep the current deployment unchanged throughout qualification.
