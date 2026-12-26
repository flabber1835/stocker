# Historical index inputs and date boundaries

Use the verified local filing tree at an explicit revision. Read only
quarterly ZIP blobs into memory with the existing Form 3/4/5 parser.
Treat date-only records as leads starting the following day. Keep submission
acceptance timestamps and date-only evidence distinct. The current SEC
submission feed supplies a bounded recent window for each requested issuer.
Omission cannot prove absence.

Index price availability by session with a verified source locator and row
count. Retain the original price strings in the original read-only files to
avoid duplicating large archives. Require a hash match on retrieval. Put
retrospective daily price observations in the separate review database.
Match the session sequence and pre-close snapshots to an independently
supplied pinned list of actual exchange closes. Use each symbol's latest
SEC snapshot available at that close, retaining all issuer matches. A
mismatch, absence, stale listing or unverified classification always remains
a review case. A report may identify corroboration but cannot authorize
trading.

For repeatability record the source pins and output hashes per generation.
Publish by renaming a completed directory on the same filesystem. Set up
incremental collection via the research user only. Captures taken after
today's close count only for future decisions. No Windows tasks or changes
to trading jobs are involved.
