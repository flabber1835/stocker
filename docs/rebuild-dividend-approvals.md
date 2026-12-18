# Dated daily confirmation input

The scheduled RC1 reviewer checks all open shadow rights, including
those retained after sale. Without an independent approval it proceeds
with confirmed assets only. The reader never downloads notices, signs
its own source or uses a broker balance. The existing
[review procedure](rebuild-depositary-notices.md) is still required.
This is an optional input for a specific session. A new approval can be
provided on a later session without changing any previous review.

Under the private daily data root, use a private directory named
`dividend-evidence`. Its optional `YYYY-MM-DD.json` is a nonempty object
keyed by open CUSIP. Each value has only these two text fields.

* `received` holds the original ISO UTC timestamp with +00:00.
* `approval` holds the lowercase SHA-256 of the independently checked
  canonical JSON scope in the depositary reader. The approved scope
  binds policy, exact URL, receipt time and SHA-256 of the response.

Store the original UTF-8 response separately as `<approval>.json` in
that directory. Use owner-only permissions for files and directory.
Prepare the responses first and publish the complete index last.
Include all record dates for each submitted CUSIP. A supplied but
malformed or altered input requires attention. A complete response
with provisional or disputed economics gives no credit. A review
timestamp is precise to whole seconds. A receipt arriving within that
same second must wait for a later attempt.

Recheck any release against the separate dated source at the first
opening preparation. Persist its exact response and approval in the
immutable review and journal. Subsequent recovery uses those pinned
bytes and the approved prior book without the external directory.
Never substitute a newer response for an old review. A missed or
deferred approval has no effect on already published days.

## Local backup boundary

The active capture root can contain one owner-only `dividend-evidence`
directory with mode 0700. Check the directory itself and never traverse
it during backup. The closed set of sealed backup paths is unchanged.
The review retains the exact evidence used for any release. Proposals
and unused responses are private external inputs.

After recovery, a prepared opening can continue from the pinned journal
at its original bound path.
An unvalued right can wait for later evidence. If the host failed after
publishing a review with a release but before its first opening preparation,
restore the original dated approval index and the matching approved response
from the independent source. A later approval cannot match the original
review. Never reconstruct the index from the review alone.
