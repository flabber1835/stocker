# RC1 local restart and replay

A restart and a local restore both begin at the last published **simulated**
close. The caller verifies the installed release, private directories and
offline database binding before entering this path. A successful result says
nothing about permission to trade, live account history or an old host's
authority.

1. Select an inclusive, completed exchange session after the SIP delay.
   Reject unsupported dates and a requested end earlier than the journal.
   Use the exchange calendar for every intervening close.
2. Take one session advisory lock shared with the ordinary shadow rehearsal.
   Check the offline journal mode, account, contiguous publication dates,
   checkpoint chain, rolling panel and latest decision. Verify each published
   plan digest, frozen request, target session and controller checkpoint.
   Each continuation and its simulated rehearsal must reference the exact
   preceding publication and account. A valid last close cannot clear an
   earlier conflict. An uninitialized
   state requires reviewed formation. Never create an origin to erase a gap.
   Reconcile the simulator separately from the model. Start from the published
   seed cash and verify each saved batch, order identity, fill and receipt.
   Account for confirmed movements and posted cash in balance order. Exclude
   unpaid claims from equity. Rebuild the simulator's gross entitlements from
   frozen action terms and the positive shares held before each opening,
   including BIL and reviewed conversion residuals. Compare each dividend
   rate and payable date with the separately recorded distribution review.
   Scheduled rehearsals always require that review. Direct projections that
   did not require a review at preparation retain their original contract.
   Retain claims after sale.
   Match the entire claim table, including security, amount, payable date,
   dividend flag and payment identity. Apply the original payment rules in
   session order. Each claim and each payment ID may settle only once.
   Require this agreement before preparing or resuming a simulated opening,
   publishing a close, restarting or qualifying a backup. Never repair an
   inconsistency by replaying a credit or discarding an unpaid claim.

   Stream the opening evidence in session order through a read-only
   server cursor. For each group of at most 32 openings, read the intents
   and their fills, rejections and registered order IDs together. Apply the
   same frozen-batch checks as the simulator, including receipt order and
   incomplete outcomes. Each opening has one plan key and each intent has
   one order ID. Require exactly one registration per outcome, consume every
   row in its group once, and reconcile the totals against all four tables
   before accepting the replay. This bounds buffered opening and fill
   history while retaining the portfolio, action IDs and claims needed
   across sessions. Stream checkpoint payloads in order too, keeping the
   complete row-version comparison. Never rely on a cached verification
   across transactions.

   Match the latest published equity using the original raw
   closes and the panel's BIL mark. Compare the resulting cash and share
   balances with the simulator, including any committed effects of the one
   dated opening still in progress. Keep that opening's unresolved outcomes
   explicit. Its effects cannot change the previous closing mark. A conflict
   blocks both replay and the isolated backup check without repairing records.
3. A read-only assessment checks independent daily receipts, the corresponding
   inventories and original price and action files, and the presence and
   structure of dated distribution reviews. Report the first missing or
   conflicting date. Check the first pending review against the actual prior
   plan, including held and pending names and any funded BIL. Report
   `evidence_only` when pending days have passed read-only assessment.
   Later records still need the ordinary model checks against their actual
   predecessors before publication.
4. With explicit application, advance one close at a time through the existing
   simulated opening, panel and projection. Use only the saved observations.
    A missing review can be completed from the original independent
    [dated observation](rebuild-deferred-review.md) once the exact preceding
    publication has been verified. Preserve the later decision time.
   A leader exchange requiring a fresh provider lookup blocks replay.
   The ordinary evening may confirm a same-day exchange through its existing
   reader even when it reuses sealed market batches. Never
   invent a review, download an old directory, contact the broker or submit
   a historical order. The established review and input digests still bind
   an interrupted opening. Before resuming, verify every saved opening price
   and simulator quote against the sealed raw opening bars, including BIL.
   An unsettled opening with terminal marks or exchange confirmations needs
   explicit review because those records cannot be reconstructed offline.
   Already published sessions retain their existing confirmation history.
   Moving an unfinished review to another absolute
   directory requires operator intervention.
5. Retain the verified prefix on failure. Resume a prepared opening with the
   simulator's existing command identities. If the rolling panel already
   advanced without a matching publication, require explicit review of the
   interrupted publication. Never roll back to an earlier book or report an
   unverified panel as complete. Recheck the published state after each close.
   Running the same request again must add no fills or duplicate decisions.

   During a single replay, check every published plan at entry and again
   on the last requested close. Between those checks, verify each new plan
   against the preceding verified request and digest. Under the offline
   lock in each fresh read-only transaction, require exactly one appended
   session and compare the ordered PostgreSQL row versions of every earlier
   publication, frozen close, equity mark, checkpoint and rehearsal. A changed,
   replaced or missing row stops replay, including on the final check.
   Keep these versions in memory only for this invocation. They cannot
   release a dispute or replace checks on the account, simulator or panel.
   Discard them on failure. Assessment, backup and retry each begin with
   full verification.

The result gives the requested date, last verified close, pending count,
number replayed and the first blocking session and reason where applicable.
Keep data collection running independently while recovery is blocked. Tests
must cover a missing middle date, a changed review, unavailable quotes, a
concurrent worker, repeated runs and an interrupted opening with no network.
