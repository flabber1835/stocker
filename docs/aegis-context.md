# Same-day Aegis Max market context

The isolated research worker can request a supplement on the original
XNYS session after its scheduled close plus 45 minutes, including short
sessions. Require a verified, same-day Testudo observation. Its SHA-256
digest, session, receipt pin and acquisition time bind the supplement.
The worker retains and independently hashes the returned bytes. Replay
decodes them offline. An absent prior supplement cannot be acquired on
a later date and represented as a contemporary observation.

Only the installed collector's private state directory and market.env
provide Alpaca authentication. Read the key and secret for fixed HTTPS
GETs to data.alpaca.markets. Keep headers out of the archive. Never use
broker routes, environment credentials, proxies, or redirects. Treasury
GETs go separately to home.treasury.gov without Alpaca headers.
Read a single private file owned by the runtime user. Reject extra keys,
hard links and unsafe header characters. Use a 12-second socket timeout
and a 256 KiB limit for each of the four responses. Reject truncated,
paginated or ambiguous results.

Preserve the original SIP raw and all-adjusted daily responses for SPY
and BIL over the previous and current XNYS sessions. Require both symbols,
valid volume and unique bars on both dates. Check the BIL raw prices
against the collector and SPY adjusted closes against its benchmark.
Use the collector's BIL raw open and close and the supplemental raw SPY
close. Take economic terms only from matching ex-date records in the
verified market-wide action capture. Support a single regular USD cash
distribution per fund or one unambiguous BIL split. Reject conflicts,
unsupported events, date gaps and unexplained adjustments. Apply the
shared cash chronology check to both funds. A declared date must be on or
before the ex-date, and a supplied record date must be between the ex-date
and the payment date inclusive. A same-day fund payment is permitted. A neutral
factor requires agreement of the raw and adjusted marks across both
dates as well as action coverage. These are observations as of capture.
Provider omissions or later corrections can still require review.
The historical action file records SPY as 78462F103 and BIL as 78468R663.
Retain those identifiers for this version. Require the adjusted prior
close to match the reported event to within half a cent, allowing price
rounding. An uncorroborated action or identity change blocks the close.
Pass both original prior closes to the policy for comparison with the
previously accepted state.

Before publishing a new supplement for the next consecutive session,
validate the complete market transition against the retained state and
check the equity panel. Quarantine a rejected payload by digest under
reviews, leaving the session open for another same-day acquisition. A
gap still permits capturing today's evidence without accepting a close.
Never replace accepted context, history or either recovery copy.
Within one locked pass, reuse the due observation and supplement after
checking the observation digest. Compare a pre-existing immutable file
before allocating and flushing a temporary file. A differing byte, unsafe
file or mismatched identity still stops publication.

Keep the official annual daily Treasury yield curve CSV responses with
the supplement. Parse the 2 Yr column to integer basis points, validate
file years and reject future rows. Pass only dates through the second
preceding XNYS session to the dated policy calculation. Apply that
calculation's freshness checks before accepting the supplement. The
worker must retain the exact annual files. Later revisions cannot overwrite
the independently retained bytes used for a decision.
