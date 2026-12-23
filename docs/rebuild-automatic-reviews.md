# Automatic RC1 distribution reviews

For verified depositary listings the [pending rules](rebuild-auto-pending.md)
extend this review to complete ordinary cash groups whose value is
unresolved. They do not grant spendable funds or settle an account claim.

The independent reviewer can supply the ordinary dated review for the
[completed-session rehearsal](rebuild-trading-day.md#completed-session-rehearsal).
It acquires evidence only on the New York session date, after the SIP delay
and after the separate collection has sealed the day. A missing predecessor
can leave [dated review observations](rebuild-deferred-review.md) for a
later decision in ordered offline replay. Collection, replay and backups
never acquire review observations. The review cannot authorize an order, resolve an uncertain
opening, move shares or report a payment.

Require the verified simulation through the preceding exchange close,
its pinned review and its original observation. Never start from a seed,
fill a gap, replace a missing prepared review or backdate a lookup. Take
holdings and pending entries from the approved plan, plus any BIL held by
the simulator. Require the same classified asset UUID, literal ticker and
exchange in both dated inventories. Keep the prior issuer and CUSIP for
continuing names. A new stock needs an unambiguous dated cash-dividend
CUSIP during its observed listing interval. Verify every CUSIP checksum
and look it up afresh against the active US equity directory. A first BIL
listing or uncertain identity needs explicit review.

For current and delayed reviews reject any asset response containing
`error` or `errors`, even when the value is empty and the identity matches.
Apply this check before retaining selected fields, and on reading a saved
observation. The same rule applies to automatic leader confirmations.

### Starting daily reviews after formation

Wait for the sealed daily collection. If the only verified close is the
seed, report `RC1_SEED_REVIEW_REQUIRED` once per run. Formation has no
pinned opening review. A fresh price or action lookup cannot supply the
missing dated evidence. If the simulator now holds BIL and the preceding
review did not include it, report `RC1_BILL_REVIEW_REQUIRED`. Neither
condition clears by repeating the same provider requests.

For each such session, independently verify the exact opening scope,
identities and actions. Supply the ordinary private dated review described
below only when the evidence supports it. Include BIL only if held before
that opening. A purchase at the first simulated open can therefore require
a second supervised review on the next session. Use the regular evening
run or ordered offline recovery to verify and pin each review. Leave any
uncertainty blocked. Automatic review resumes when the preceding review
and both dated captures support it. No step grants trading permission.

Before preparing a new opening after formation, check that every reviewed
CUSIP passes the same checksum required for automatic continuation. For a
review containing BIL, also require a checksum-valid CUSIP and the exact
dated asset ID for the literal BIL symbol, with an excluded OpenFIGI
classification, composite and share class. Apply these checks also when
assessing the next unprepared opening offline. A valid checksum cannot
prove an issuer or connect a CUSIP to an asset. The independent reviewer
still supplies that evidence. Existing prepared openings and completed
reviews retain their original pins.

### Automatic checks

Request all qualities and action types again for the exact symbols over
the full processing window. Reject incomplete results and compare with
the market-wide capture in both directions, including provider identities
and terms. Check overlapping past distributions against yesterday's
capture. Only ordinary USD cash dividends can pass automatically. Other
actions, disputed identity, changed historical evidence and unsupported
terms require an operator.

Independently request literal raw and dividend-adjusted SIP bars on both
sessions. Match the raw open and close exactly to the sealed prices
and require an unchanged split basis. Late trades can increase daily
SIP volume without changing those prices. For each day require positive
sealed volume and equal positive volumes in the two review responses.
Allow an increase only in whole shares within the exact integer range
of the stored volume. Reject decreases. Keep the sealed volume for all
ranking, liquidity and execution decisions. Bind the later values to
the review evidence only. Use the same checks for deferred observations
and pending rights. Retrospective formation still requires an exact match.

Quiet names must have unchanged prices across adjustments. For an
ex-date dividend require the same bounded price-factor evidence used in
formation, in addition to the matching rate and payable date. These
separate Alpaca observations can detect discrepancies but share a provider.
They cannot prove the absence of unreported events or timely publication.

Publish one private `reviews/YYYY-MM-DD.json` in the existing format by
atomic create, with a reference binding the dated evidence and observation
time. An existing file wins, including a concurrent manual publication.
Invalid or unresolved reviews keep blocking. Never replace a review or
modify the original batches. The rehearsal still verifies and pins the
review and checks settlement under its existing rules.

Use the existing 80-character reference field. Encode `auto:`, ten decimal
UTC epoch seconds, a separator and 64 URL-safe base64 characters. The
payload contains the full SHA-256 of the verified daily receipt bytes
followed by eight bytes of the provider evidence fingerprint and eight
bytes of a checksum over that fingerprint, the receipt hash, observation
time and canonical review contents. The checksum detects accidental edits
before the journal pins the review. It cannot authenticate a deliberate
rewrite by someone with access to the directory. Automatic reviews never
carry supplemental manual settlement instructions.
The receipt binds the capture time, inventory and input digest. Reject
a missing or different receipt on reuse, including before an opening is
prepared, during offline replay and when checking recent publications.
Never refetch prices or actions for an opening with an automatic review.
Before repair or collection replaces a missing receipt, check the dated
review and the observations for this and the next trading session.
They can bind exact receipt bytes before the opening journal exists.
Restore only a retained receipt satisfying all those hashes, otherwise
stop without refreshing the inventory or downloading replacement batches.
Separate checks for terminal leader identities still apply.
Reserve the prefix `auto:` followed by a digit for these references and
reject malformed ones. Other references keep their manual review behavior.
For a prepared opening, read its original reference by both session and
plan request ID from the simulator journal.

After a host move, an already published prior close may use its saved
opening evidence to validate the previous review. Require the exact account,
request, digest, listings, distributions and absence of settlement or
leader exceptions. Keep unfinished openings pinned to their original
directory. A changed review or an exceptional settlement requires manual
review. Apply the same completed-close proof when collection continues
ahead of the last decision after relocation. Reject a raw versus
split-adjusted price difference on either date
for any name under review, even when both dividend queries are quiet.

## Scheduling and recovery

The staged `shadow_host.py run` supervisor requests an automatic review
before attempting the simulated evening. The standalone rehearsal and
direct supervisor retain their manual default. No timer is installed or
enabled by staging. A valid review can already exist. Otherwise wait for
the independent collection that starts at 16:17 New York time. Use the
existing nine attempts at five-minute intervals for a missing receipt or
transient provider failure. Once the daily receipt exists, validate the
frozen inventory without another online inventory refresh. Check the
clock throughout the review and again before starting the simulation.
Reject a reversal between any two readings, including across the return
from a provider lookup. The scheduled evening cannot start at or after 17:00.

On a scheduled repair pass, run `shadow_host.py repair` and then run
`shadow_host.py review` once even if collection returned a failure.
Today's receipt can be complete while an older collection still needs
attention. The second process independently rechecks the host, clock,
journal and required evidence. From 17:40 New York time through the end
of that session date it can supply a missing review or save dated
[observations](rebuild-deferred-review.md) for a delayed decision.
It cannot acquire missing batches, backdate a lookup, retry an opening
or advance the book. A morning, weekend or holiday wake skips review.

Keep the idle condition and shared 25-minute service limit. A failed
command makes the service fail even when the other succeeds. A timeout
or interruption can still prevent an observation. Replay and backup
follow in their original isolated services, including on failure. An
unresolved gap keeps blocking ordered replay. Direct repair remains
collection only.

## Job selection and staging

Select exactly one supervisor mode before any provider or database work.
The host maps `inventory`, `capture`, `run` and `review` to inventory,
capture, automatic evening and late review respectively. Only `run`
selects the automatic evening. The direct supervisor still defaults to
manual review and accepts its previous keyword combinations. Reject an
unknown mode or conflicting selections. Repair retains its own command.

The host scripts share template substitutions only. Keep separate explicit
lists for the ordinary eighteen units, the opt-in opening pair and the
opt-in opening monitor pair. Rendering any set leaves the other sets absent
from the new directory and never installs or enables a job.
