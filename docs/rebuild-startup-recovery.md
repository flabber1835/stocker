# Can Stocker catch up after several days without the Dell?

**Decision proposal for RC1. Design only.** Reviewed against [rebuild at 4983a0c4](https://github.com/flabber1835/stocker/tree/4983a0c43846f2440371300bbfc979d62d50e9d3). No activation, trading approval, backup job or change to the strategy is proposed in this review.

## Verdict

**Use one recovery process after every start.** A replacement host first needs a compatible installation and a manually supplied, verified state. From there it runs the same checks as the original host. With the same verified starting state, rules and evidence, the model should reach the same result session by session, without another 126-session warm-up.

**An arbitrary shutdown cannot be recovered exactly from the current online sources alone.** A powered-off computer cannot observe which securities qualified each day. A restored copy may also be missing evidence of what the old computer did. Those are two different problems. Fixing either one leaves the other.

| Starting condition | What the proposed process can do | What still needs attention |
| --- | --- | --- |
| Restart with no missed close | Verify the stored close and any unfinished work | Check for pending orders even if zero sessions are missing |
| Processing stopped, but all dated evidence survived | Replay each missed session in order | Verify the account separately before a new proposal |
| Computer was off and no one captured dated evidence | Identify the first gap and keep the last verified result visible | Obtain qualified historical evidence or remain paused |
| Older copy from a period with possible trading | Bring the model forward if evidence permits | Prove sole control and reconstruct actual events and local authority. Trading can stay blocked even with a current model |
| NAS unavailable while the Dell is healthy | Continue normal operation | A future transfer warning must have no effect on trading eligibility |

**What the tests showed.** With the December 16 stock list hidden, the [restricted replay](rebuild-recovery-evidence.md#4-can-the-model-predict-the-close-without-seeing-the-daily-list) reproduced the strategy decision using recorded quotes and explicit assumptions. It missed changes in the directory. In [125 two-session stress tests](rebuild-recovery-evidence.md#5-what-if-one-stock-disappears-for-one-day), changing one stock's eligibility changed holdings in four windows. Exposure agreed in all 125. The same exposure can conceal a different portfolio.

The first operational deliverable should be a **read-only readiness report**. The first proof of recovery should use an isolated simulator. Backups stay deferred until the recovery tests pass and the limits of supported outages have been accepted. A green simulation cannot authorize PAPER. LIVE remains forbidden.

For the evidence choices see [how to cover a power-off gap](#how-to-cover-a-real-power-off-gap). For the proposed go or stop tests see [the qualification plan](rebuild-startup-recovery-tests.md).

## A Thursday restart

Assume Friday is the last verified close. Monday through Wednesday are exchange sessions. Thursday at 08:00 New York time the machine starts.

1. Check Friday's saved plan for Monday and any later work left halfway through. Determine what happened to any existing orders independently.
2. With complete dated inputs, apply Monday's modeled opening and close, then Tuesday's and Wednesday's. Record each decision, including the decisions that produced no trade. Use the same book and controller used on an uninterrupted day.
3. If the model entered a stock on Monday and left it on Wednesday, and the actual account never held it, the remaining account difference for that stock is zero. An order that did fill at the broker is accounted for exactly once.
4. Wednesday's close can produce a proposal for Thursday only while the ordinary opening rules still allow it. Finishing at noon does not authorize a late order. Wait for Thursday's verified close and calculate a new proposal for the next eligible session.
5. If Monday's listings are missing, show **Last verified Friday · Monday listings missing · no order proposal**. Keep collecting Thursday's evidence separately so the problem does not spread.

A fresh installation with no valid state follows the separate cold-start procedure. Never silently reset the book, controller or account during recovery.

## The evidence problem

Imagine a stock that qualified on Friday and appears under the same identity on Tuesday. If it qualified on Monday, its history can continue. If it dropped out on Monday and returned on Tuesday without a verified continuation, the daily rules restart its history. In both cases the downloaded prices and Tuesday's raw listing can look identical. Only the first history may meet the 127-close ranking requirement. Even a stock the account never owned can change a later purchase.

| Evidence | What can be obtained later | What must survive or be proved independently |
| --- | --- | --- |
| Listing identities and classifications | [Alpaca assets](https://docs.alpaca.markets/us/reference/get-v2-assets-1) and [OpenFIGI mapping](https://www.openfigi.com/api/documentation) can identify instruments. OpenFIGI can include unlisted names. Neither documented request reproduces the complete equity eligibility decision at a chosen past observation time. | Dated population including exclusions, missing answers, identifiers, exchange, classification policy, first continuous observation and the earlier answers each entry references. Prove completeness and resolve conflicting identities. |
| Prices and benchmarks | [Historical bars](https://docs.alpaca.markets/us/reference/stockbars) support historical intervals, adjustments and symbol mapping. The as-of parameter concerns symbol identity. | Original prepared data, or independently verified prices for an unprepared session, in the correct units. Preserve raw opening and closing prices, volume, split-adjusted signal prices, the two benchmark marks used to chain the SPY return and the BIL sleeve marks. |
| Dividends, splits, mergers and renames | [Alpaca corporate actions](https://docs.alpaca.markets/us/reference/corporateactions-1) can arrive late. A processing date does not prove when a record first appeared. | Original response scope and cutoffs, event identities, independent session review including explicit quiet days, leader and successor evidence, movement and settlement records when applicable. A payable date alone cannot create a cash credit. |
| Strategy state | The same pinned strategy can recompute transitions from a complete earlier point. | Entire model book, pending entries and exits, lots and claims, cooldowns, rolling 300-session panel and identity history, peak and measurement history, controller checkpoint chain, rule versions, simulator and next plan. |
| Actual account | [Account](https://docs.alpaca.markets/us/reference/getaccount-1), [positions](https://docs.alpaca.markets/us/reference/getallopenpositions), [orders](https://docs.alpaca.markets/us/reference/getallorders-1) and [activities](https://docs.alpaca.markets/us/reference/getaccountactivities-2) describe broker state and events. | Original account binding, durable intended quantities, approvals, submission claims, receipts, holds, disputes, verified statement boundary and proof that the previous host can no longer submit. |

**Correction to the earlier proposal to discard downloadable prices.** Ordinary downloads may be replaceable. A prepared opening checks a digest of the normalized prices and actions and requires the original prepared files. A digest detects a change but cannot recover missing inputs. A later split can change the adjusted Monday series fetched on Thursday. Retain the exact prepared evidence and the verified rolling state. Decide which redundant data can be omitted only after recovery by re-download passes comparison.

The [cold formation procedure](rebuild-formation.md) corroborates historical identity for a present-day population. That is useful when starting fresh. It cannot establish all the names that were eligible in a missing daily population. Reusing it as daily evidence would silently change the strategy.

## How to cover a real power-off gap

| Option | Result | Decision |
| --- | --- | --- |
| Dell alone with today's public interfaces and no surviving observations | Safe detection and partial progress up to the first missing required record. No general proof of exact catch-up. | Support this honest fallback. |
| Independent daily recording of market evidence | Can cover complete power-off days if it captures the same accepted inputs and independent review evidence used for normal operation. | Evaluate only if exact unattended recovery is required and the local evidence is insufficient. Requires separate approval and a real comparison trial. |
| A historical data service | Could fill a gap only for the dates, fields, timing and identities it can prove. Corrected history may differ from what was known at the close. | Qualify coverage before relying on it. No additional subscription assumed. |
| Substitute today's stocks, freeze Friday's names, skip a date or run a new warm-up | May generate plausible numbers while changing rankings, timing and ownership. | Reject as exact recovery. A different economic policy requires its own decision. |

The independent recorder would have no portfolio, execution rights, order interface or backup role. The NAS remains a storage destination. A recorder would need a separately approved location that stays available when the Dell is off, appropriately restricted data access and permission to retain these inputs. If the required listing or review evidence cannot be gathered under those conditions, this option fails qualification.

The recorder must capture enough to resolve **all** candidates, unheld leaders and possible successors without knowing the Dell's portfolio. Include the dated listing snapshot, raw identity responses, classification provenance, price and action batches, benchmark and sleeve data, and independent source material for reviews. Record the true acquisition time, session, query scope, pagination completion, version and integrity of each batch. Reuse only verified, unchanged answers under the same carry rules. Validate completeness independently of the number of rows returned.

For exact equality, normal processing and recovery must consume the same selected daily version. Two independent pulls minutes apart may differ. Compare a proposed recorder against ordinary captures before making it authoritative. If the recorder fails while the Dell is up, ordinary verified local collection can continue. Preserve which version won. A conflicting later version goes to review. A recorder outage alone must never invalidate an otherwise complete local day.

Scope each review from that session's predecessor after replay reaches it. Allow a later independent review only if it can prove the required facts for that date under the existing rules. Record when the review actually happened. Never generate a silent all-clear from an empty feed. Some events can still require a person. Until this dependency is proved, describe the feature as **assisted recovery**. A valid retrospective review cannot establish that an opening could have traded on time.

### Use the last verified population before requiring new infrastructure

Start with the local evidence. The [historical investigation](rebuild-recovery-evidence.md) found that even one uncertain session can change the book. Gap length alone cannot establish safety.

1. **Start with what Stocker knew.** Preserve the complete earlier catalog, decisions and unresolved identities, historical series including those approaching ranking age, held and pending names, issuer links, prior leaders, rolling histories, action claims and all dated reviews. Include excluded names when checking changes. Do not reduce a real recovery point to the 2,864 names in the formation experiment.
2. **Acquire the missing dates.** Compare saved identities with later listings and actions. Track both ends of renames, splits, mergers, delistings, changes of exchange, entirely new listings and possible ticker reuse. Use dated option or dividend links, literal raw and split bars, volume and official exchange closes as corroboration. Preserve the actual acquisition date. Require independent review and posting evidence where applicable. Never backdate today's directory or treat matching endpoints as proof about the intervening days.
3. **Replay in isolation.** Advance from the real predecessor, one date at a time. Re-evaluate continuity as of each date. A later failed closing check must never erase a stock from an earlier ranking. A missing print proves a missing check only. Keep the unresolved name and date visible. Require review instead of deleting a holding, a leader or a candidate. A genuinely new listing starts its own history. Never let a later reappearance bridge an unproved interval.
4. **Separate the results.** Only verified dated evidence can support exact replay under the existing rules. With weaker evidence, produce a labeled research comparison only. Keep it separate from the authoritative panel, plan and order journal. Compare candidate sets, ranking history, controller inputs, book and next decision independently. Where the range of plausible histories cannot be enumerated or bounded, report uncertainty even if sampled variants agree. Any material gap, changed outcome, missing review or unsupported holding stops advancement of the official state.
5. **Bind identity to evidence.** Even if the quantities and target match, changed inputs can change a request and its digest. Never relabel a reconstruction as the original result, copy approvals or submit an old order. A recovered proposal still needs the account and approval checks below.

The daily collector normally observes dated listings. The cold-start auction requirement is an additional historical identity test. Applying it blindly every day would introduce a different membership rule. This design keeps that test diagnostic wherever it cannot establish the ordinary daily facts.

### Can uncertainty be shown to have no effect?

Use this analysis only to explain a gap and prioritize the evidence to find. It confers no publication or trading authority.

- **Separate new listings from returning ones.** A genuinely new, unrelated security with no qualifying history cannot rank until it accumulates 127 qualifying closes. Check for an older identity, reviewed successor or existing holding before relying on that observation. Carry forward the possible start dates for future decisions. An established name can lose its history after a single absence.
- **Count the stocks that could rank.** Both [momentum selection](../rebuild/stocker_batch/ranking.py#L110-L114) and [recent-return leadership](../rebuild/stocker_batch/v3_warmup.py#L64-L73) take the larger of 25 and one tenth of the ranked count rounded up. Check every feasible count, including the minimum of 25. If the cutoff moves, a low-ranked stock can affect both groups. Check ordering and ties within each group separately.
- **Check consequences over time.** Where possible compare every history consistent with the evidence or prove bounds that cover all of them. Include held and pending names, claims, successor links, previous leaders, preferences, cooling periods, previous ranks and retained price histories. Compare the first different input, first different decision and any later divergence separately. If the range is unknown or any path requires review, show the earliest unresolved date and reason.
- **Keep the verified state intact.** Agreement today can coexist with different rolling histories tomorrow. Report a matching decision as a diagnostic result with its assumptions. Resume authoritative replay only with verified dated evidence and completed reviews. A restart and a manually restored state use this same rule.

## One startup procedure

### 1. Establish control and find the last consistent state

Start every launch with execution closed. Use the same entry point on boot, manual restart, timer wake, process recovery and restore. Backups and the NAS are absent from this procedure. A restore supplies files locally before startup. The deployment default stays simulation only.

- Verify the release, calendar, strategy and configuration versions, database schema, account and journal roles. Check file integrity and the configured private storage. Refuse a mixed restore, incompatible version, altered checkpoint, missing dependency or unexpected account. Keep credentials external.
- A replacement host needs verified local database and path bindings and positive evidence of exclusive account control before any future submission. Stop and disqualify the old writer or use an independently verified exclusion mechanism. A lock inside a copied database cannot exclude another computer. If the old host cannot be accounted for, only isolated model work may proceed.
- Hold a single recovery lease with a generation number. All opening, closing, approval and dispatch paths must check the same durable hold. Serialize state changes under the established writer and account locks in one documented order. Hold no database transaction open during downloads. Recheck ownership and generation at each write. A stale worker may finish a read but cannot publish or submit.
- Find the newest internally consistent close. Verify the publication, predecessor, frozen inputs, panel digest, simulator identity and marked equity, book, controller checkpoint, next session and plan digest together. Track the last independently reconciled account event separately. Neither the newest file nor the shutdown time is a recovery boundary.

### 2. Find unfinished work before fetching anything new for it

| Durable state | Safe action |
| --- | --- |
| Valid close with a matching current panel | Reuse it. Verify the predecessor chain and inspect any subsequent work. |
| Next opening was prepared | Recover the original review, settlement, quotes, identities, previous plan and exact input files. Missing or changed evidence stops that step. |
| Simulated fills exist but the opening is incomplete | Resume the same simulator IDs and receipts. Never seed a second account. Block an unresolved simulated result. |
| Rolling panel is one session ahead of the publication | Verify its link to the prepared opening and completed simulation. Finish the pending close from that panel. Never apply the opening twice. |
| Close was published before the process died | Verify and reuse the published result. Rebuild the display or progress report without rerunning that close. |
| Multiple branches, missing links, unexpected dates, partial imports or conflicts | Quarantine the candidate. Keep the last defensible state visible with its date. Require evidence repair. |

**Interruption on an older installation.** The existing rolling panel can already have overwritten Friday's data and the simulator may have changed. Friday's digest alone cannot recreate the panel. Require the original next-stage evidence and proof of its chain, or reconstruct from a trusted predecessor image and compare before continuing. If neither is possible, stop. A previously saved Friday page is historical only. The present report command may be unable to render Friday from this mixed state.

Existing prepared review identities include an absolute directory. On another host, preserve the original logical path for an unfinished session or stop for a reviewed migration. Future records should use versioned, location-independent content identities. Never edit an old receipt to fit a new path. Host-specific service pins must be qualified again separately from portable economic state.

### 3. Determine the exact work list

Use a verified clock and the pinned New York exchange calendar. Freeze the latest session whose actual close plus the current 15-minute data delay has passed. A closed session can be due but still lack data. Count each exchange session after the verified close through that boundary, in order. Never use elapsed weekdays or pretend that the system clock is in the past.

- Before today's close is eligible, use the previous eligible session. Respect holidays, early closes, daylight saving and the supported calendar range. Refuse unexplained future state, stale clocks or a backwards clock jump.
- Independently check for an unverified opening today, even on a zero-gap restart. A close can be current while an opening is unresolved.
- Preserve today's genuine observations on time in a separate intake area while earlier dates are being repaired. Inserting Thursday into the ordinary inventory first could break continuity and prevent processing Monday. Resolve fresh classifications today wherever interrupted history makes reuse uncertain. Preserve both their actual observation date and any verified earlier answer. Apply the ordinary carry rules when the predecessor becomes available. A still-missing required answer after midnight remains a gap. Never backdate the current collector.
- Re-evaluate the boundary and opening window before declaring the system current. If another close became due, extend the run in order. A missed deadline cancels eligibility for that opening. It never justifies rushing a publication.

### 4. Advance one session at a time

For each session, validate the evidence against the immediately preceding state. Resolve identity, classifications, eligibility continuity, exclusions, pending actions, prior leaders, opening scope, independent distribution review and settlement. Use the correct raw tradable prices and signal scale. Check split factors at both boundaries, literal tickers, exchange and asset continuity, SPY ratios, BIL and every required action. A present-day CUSIP lookup cannot establish a historical leader exchange.

Record an immutable session manifest with predecessor, input identifiers and hashes, effective and observed dates, source, review, calendar, simulator identity and rule versions. Use the logical journal, session, verified predecessor and rules as the key. The same key and contents reuse the result. Any different contents for a committed decision follow the [correction procedure](rebuild-trading-day.md#recovery-after-a-correction-or-missed-execution). Preserve the earlier decision and its entire execution record.

Run the existing simulator, Wealth Core and Sentinel on the accepted manifest with broker access disabled. Apply each modeled opening, action and settlement once, advance the rolling data, then compute the close and next plan. Preserve cash, pending claims, cooldowns, peaks, controller history and rearming rules. Broker results cannot change the model. An old simulated fill is never an account receipt.

For ordinary missing dates, save each completed session and its progress together. Keep any mutable work in an isolated staging area tied to the last verified publication. A new close becomes visible only when the panel, book, checkpoint, simulator totals, plan and predecessor all match. A failed step can leave a resumable stage, never a partially current dashboard. A correction to published history instead requires a separate complete candidate and one atomic switch after validation. Prevent dispatch throughout both paths.

Limit each invocation by time, disk and retry budget. Persist progress and resume from verified evidence. Retry transient reads with bounded delays. An identity conflict, missing past observation, unresolved review, custody uncertainty or an unexpected correction requires evidence or operator review. Never skip ahead to improve a progress count.

### 5. Establish what happened at the account

This step is a design for future authorized account recovery. In simulation mode use a fake broker or recorded fixtures only. Show **account not checked** when no account check is authorized. A problem on this side must not influence stock selection or exposure.

1. Preserve every existing hold and read the last verified account boundary, including pending approvals, commitments and unknown outcomes from any earlier date. Verify the expected environment, clock and account identity. Inspect any potentially active orders promptly even while historical model processing is blocked.
2. Read cash, positions, all working orders and complete order and activity histories with overlap from the last trusted point. Include older orders that changed or closed during the outage, still-open orders, replacements, cancellations, dividends, splits, cash movements, corrections and reversals. Include non-trading days in the cash timeline. Fetch every page and detect repeated cursors and incomplete coverage. Collapse only identical overlaps by stable ID. Preserve changed status, terms or amounts as distinct versions and verify the transition or require review. Recheck the boundary for events that arrived during the scan. Never infer completion from a capped result.
3. Match original internal IDs to [broker order IDs](https://docs.alpaca.markets/us/reference/getorderbyclientorderid), terms, account, dates, fills and statements. Reconstruct the changes to shares and cash by asset and compare with a fresh snapshot. A matching balance alone cannot prove a complete history. Record broker-only evidence separately from local approvals.
4. Keep an unresolved submission UNKNOWN. Investigate orphan orders, active orders, unexplained activity, partial fills and missing or mismatched receipts. A timeout or failed lookup does not prove an order was never sent. Never resend, cancel, mark failed, fabricate a no-trade receipt or clear a dispute to make the totals agree. Use the existing reviewed resolution only where all its prerequisites survive.
5. If a restore may have lost approvals, claims, an account target or a hold, require trustworthy surviving evidence. Broker records cannot reproduce a local decision never sent to the broker. Without that evidence, leave execution blocked. An operator-approved new account starting point would require a separate design, explicit reconciliation and retained unresolved history. It is outside this proposal.

**Important limit for disaster recovery.** A once-daily copy can be older than the most recent trading activity. For unconditional recovery of local execution authority, every relevant change would have to survive loss of the host by some independently durable means. A daily transfer with a non-blocking destination cannot guarantee that. The proposed first version accepts a review stop after such a loss. No new replication service is assumed.

### 6. Calculate only the difference still needed

This is a proposed extension to the execution planner. The current normal preview assumes the account already holds the expected previous names. It can reject a missed rotation. Comparing just the last two model exposures can also miss changes during an outage.

Walk the intended decisions, starting with the last verified account targets. Identify a holding by permanent security, slot and original entry signal. Follow the [persistent share rules](persistent-account-share-targets.md) through each entry, exit, exposure transition and authenticated change of units, including the Treasury bill sleeve. Preserve continuing quantities through ordinary price drift. A sale and re-entry in the same ticker begins a new holding period.

| Situation | Result for the current proposal |
| --- | --- |
| Model bought and later exited a stock during the gap. Account never held it. | No adjustment for that stock. |
| Model moved from A to B. Account still owns A. | Verify both identities and the missed transition. Propose only the remaining exit from A and the currently justified entry into B. |
| The account already owns B after a verified fill missing from the initial local view. | Account for the confirmed fill once. Never repeat that purchase. Missing local authority still blocks release. |
| Exposure went from 55% to 100%, then 55% and 55% again. | Inspect both resizes and sleeve changes. Equal final percentages alone do not prove equal quantities. |
| Ten shares became twenty in a verified two-for-one split. | Convert the target once. Twenty confirmed shares need no split-related adjustment. |

For a surviving verified quantity, compare the unit-adjusted target with the confirmed holding and any attributable commitment. Unsettled or uncertain orders block new dispatch. Preserve the exact fractional balance on full exits. For missed entries or resizes that were never funded, retain the model decision and size a **new current proposal** under the approved account allocation rules using current verified resources. Never invent historical account fills or equate simulated shares with account holdings.

**Sizing proposal for review.** Reuse a saved, still-applicable retained quantity after a verified partial reduction. Unresolved partials remain blocked. If there is no missed resize, keep continuing lots and BIL unchanged, set obsolete episodes to zero and use ordinary prior account equity per slot times exposure for surviving unfunded entries, in canonical slot order. If a resize was missed and never funded, propose one fresh transition to the latest accepted model weights, with BIL at the defensive weight. Include the verified value of obsolete holdings in account equity before planning their exit. Value each asset once. Net overlapping symbols only after proving lot identity. Defer ambiguous mixed lots, re-entry or uncertain allocation for review.

For example, a current transition value of $900 and ten confirmed shares at $100 imply a reduction of one share. The same price move on a continuing ten-share target with no resize implies no trade. Apply the existing decimal precision, retained-share rounding and cent rules. Stage sales before purchases. Projected proceeds are unavailable until confirmed. Reserve cash, enforce the existing exposure caps, long-only and unlevered guards, and report any funding shortfall. If the complete plan cannot be funded or its basis proved, require a new reviewed proposal instead of silently picking winners or scaling amounts. Never promise historical execution prices or returns.

Recovery ends with a report or an unsigned proposal. It has no authority to submit. A later, separately authorized opening requires one current plan for the exact account, date, evidence and rule versions, fresh approval and renewed checks under exclusive ownership. Recheck every leg against intervening orders, funds, positions, clock and disputes. Preserve stale approvals as evidence and never use them to authorize changed terms. A [conflicting approval for the same session](../rebuild/stocker_batch/rc1_approval.py#L67-L78) raises a dispute. Respect that hold. Without a separately approved supersession procedure, resolve the conflict and wait for a later eligible session. If the opening window passes, obtain the next valid plan through the ordinary close cycle.

## What the owner should see

Keep the last verified session, latest due session, remaining dates, current stage and earliest blocker visible. Show three independent results with timestamps.

| Question | Example result |
| --- | --- |
| Is the strategy current? | Through Wednesday. Three sessions replayed. Next plan for Thursday. |
| Is the account reconciled? | Pending. One order after the restored copy needs review. |
| Can anything trade? | No. Recovery has no submission authority. PAPER disabled. |

A stale page must carry its original date and a visible warning. Distinguish waiting for the data delay, collecting, actively replaying, waiting for specific evidence, retry scheduled, operator review and current. Include the next safe action. Hide identifiers, secrets and broker payloads. An existing attention marker still requires review. Data availability, trading readiness and future NAS transfer health must remain separate.

## What is already there and what is missing

These references describe the reviewed base. The implementation proposal above goes beyond current RC1.

| Existing behavior | Required change |
| --- | --- |
| [Scheduler](../rebuild/stocker_batch/rc1_schedule.py#L51-L100) runs a bounded window for today. The [watchdog](../rebuild/deploy/shadow_host.py#L92-L112) reports a missed close. | Add a separate startup and catch-up path. Keep the evening and opening deadlines unchanged. |
| [Listing collection](../rebuild/stocker_batch/rc1_universe.py#L17-L27) uses current assets. [Inventory](../rebuild/stocker_batch/figi_cache.py#L101-L157) prevents backdating. | Add a separately verified dated import path with provenance. Preserve the current observation guard. |
| [Preparation](../rebuild/stocker_batch/rc1_rehearsal.py#L35-L68), [review pin](../rebuild/stocker_batch/rc1_rehearsal.py#L173-L213) and [input recovery](../rebuild/stocker_batch/rc1_collect.py#L200-L235) support a specific predecessor. | Inspect unfinished stages, qualify portability and feed verified sessions in sequence without current lookups during replay. |
| [Collection](../rebuild/stocker_batch/rc1_collect.py#L305-L311) replaces the rolling panel before [publication](../rebuild/stocker_batch/rc1_project.py#L52-L88). [Reporting](../rebuild/stocker_batch/rc1_report.py#L15-L46) expects them to agree. | Keep the last complete state readable during staging. Recover correctly after either commit. |
| [Past resolution](../rebuild/stocker_batch/rc1_resolution.py#L45-L81) needs an existing approval, digest and matching evidence. A full 100-row response stops it. | Add complete read-only discovery and pagination. A missing local history needs separate proof. Keep the rejection until proved. |
| [Ordinary preview](../rebuild/stocker_batch/rc1_targets.py#L30-L64) checks the previous holdings. [Resize detection](../rebuild/stocker_batch/v3_cycle.py#L200-L204) compares adjacent exposures. [Allocation](../rebuild/stocker_batch/v3_allocation.py#L20-L69) rejects obsolete holdings. | Add a separate difference calculation in execution that uses the full intervening decision history. Reuse approved rules without loosening the normal path. |

## Decision before implementation

The next test requires genuinely separate daily observations. Follow the [remaining qualification plan](rebuild-startup-recovery-tests.md) with the middle inventories withheld. Test the first case with a verified predecessor, a missed day, its return day and a following decision. Then extend the intervals. No permanent recorder, new subscription or NAS connection is assumed. If independent evidence remains unavailable, support captured sessions and a clear stop at the first unverified day. Exact unattended coverage of those missing sessions would require a separately qualified source. Account history has its own proof requirements.

The proposed first release blocks ambiguous account history and produces previews only. A separate review must settle the missed-resize sizing policy and whether loss of local trading authority is an acceptable manual recovery case. No change here grants automatic trading or starts backup work.
