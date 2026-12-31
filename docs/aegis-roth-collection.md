# Native collection for the held Roth host

The [independent support service](aegis-roth-support.md) acquires a new
session outside the sealed 5.4 runtime. Its caller supplies only the Roth
Alpaca key pair to the adapter after explicit data access approval. Keep both
values out of arguments, logs, frames and inherited environment variables.
Never import the old trading installation's configuration, account ID or
credentials. There is no PAPER network destination. The existing supplement
helper passes its old listing label to our injected callback. Interpret it
only as a request for a validated CUSIP, never as a transport address.
The only permitted use of api.alpaca.markets is GET of
the active US equity listing inventory and individual asset records by
validated CUSIP. The data host supplies SIP bars and corporate actions.
Public OpenFIGI mappings and Nasdaq and Treasury data use separate requests
without credentials. Reject redirects, oversized or incomplete responses
and credential echoes. No account check, trade operation or fallback
provider is available. This requires access to both market and listing
services. Missing entitlement blocks qualification.

Start from the verified preceding native record and matching replay state.
At the scheduled XNYS close plus 45 minutes or later on that New York date,
obtain the entire active listing inventory. Apply the existing FIGI policy.
Carry the original observation and continuity dates only for an unchanged
UUID, ticker and venue. Query new, changed and previously unresolved listings
in public batches of ten and reset continuity after an identity change.
Use the standard RC1 daily SIP and action capture rules. Keep the dated
native receipt, catalog, quotes and terms bound together using the existing
Testudo codec.

Build a version 5 Max context using the same acquisition window, fund
and yield inputs, equity scope and Nasdaq and CUSIP checks as the reviewed
daily worker. Do not import a desktop issuer cache. Unproved issuer identity
remains unresolved. Validate the capture and supplement together and return
a digest of the three standard day files in a private empty staging directory.
Only the downstream offline replay may accept or publish a generation.
Discarding scratch files cannot authorize replacement of accepted history.
The caller serializes acquisition and checks for retained evidence before
accessing any provider.
