# Rebuild exchange calendar and warning audit

The offline test run at `e802177e6` produced 108 warnings of one kind.
The pinned exchange-calendars 4.13.2 constructor reads the open, break
start, break end and close columns through pandas Series.values. Pandas
3.1.2 warns once per column that a future release will return a different
timezone-aware representation. The four readings produced UTC nanoseconds
identical to explicit conversion for all 26,124 supported sessions.

Four warnings occurred during collection. The bootstrap tests generated
56 and ranking-window tests generated 48. A retained test recipe requests
an XNYS calendar with the library default dates. The exchange calendar
dispatcher replaces its previous XNYS range on a request for a different
range. Alternating between the recipe and the fixed range repeatedly
reconstructed both calendars.

Keep one lazily constructed, process-local XNYS calendar for the fixed
1997–2100 bounds. Treat the object as read-only. Validate the requested
date on every call. Separate callers may still request their own date
range. Retain the original ranking fixture and its digest. No market
inputs, plans, timestamps or account information are cached by this change.

Keep the upstream deprecation visible. Do not change dependencies or add
a warning filter to obtain a clean log. Require the clock conversion test
and the existing early-close, daylight saving and ranking checks to pass
before changing either dependency. Review any new warning source separately.
