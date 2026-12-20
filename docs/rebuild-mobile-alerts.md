# Private mobile alert journal

Use Node 24 and `openAlerts(absolutePath)` from `alert_journal.mjs`.
Keep a separate SQLite file at an absolute path in the owner's private
local state directory. The caller validates subscriptions, supplies a
current validated mobile view or null, and handles delivery. The journal
has no broker connection, account settings, scheduling or trading role.
It stores subscriptions, delivery state and recent opaque confirmed fill
IDs and dates. Keep this file outside the release and trading backups.

Treat an unavailable view, missing plan or fills, or any failed health
check as one incident per device. A healthy plan and empty fills list
with passing checks need no alert. Queue one problem on entry and
one resolution on recovery. Discard older observations. A lost view needs
a newer observation to clear the warning. While offline, keep only the
latest queued health state and one pending fill notice per device. No
financial details or diagnostic text enter either notification.

While an automated opening is [independently confirmed in
progress](rebuild-mobile-sources.md), the publisher may attach a UTC
`activeUntil` to the passing Alpaca fills check. Keep fills null. Expire
this observation after six minutes (one polling interval plus a minute)
or at the opening deadline, whichever comes first. During that interval
only, if the plan is current and all checks pass, preserve the existing
incident and fill baseline without queuing a problem or resolution.
Missing worker evidence on the next poll, another failed check, a missing
plan or expiration must still warn. Verified fills resume normal handling.

Use each device's first available fills as its baseline. Renewing the
same endpoint preserves its baseline. Null fills leave the baseline alone.
Coalesce new IDs into one fill notification per fresh observation. Retain
at most ten dates and 2,048 IDs, covering the publisher's recent five
approvals. Retire whole dates and ignore reintroduced older history.
Reject oversized batches or an unrepresentable day without partially
advancing the observation.

Accept up to 32 devices and 8 KiB of serialized subscription data per
device. Commit each delivery attempt before calling the sender. Retry at
most twice, after one and then five minutes. Remove expired endpoints on
HTTP 404 or 410. A crash after acceptance but before recording success
can repeat the latest notification. Reuse a fixed generic tag for each
channel and persist the retry limit across restarts. Never hold the
database transaction open during delivery.
