# Aegis Max external watch network contract

The Windows watcher uses the existing authenticated [dashboard heartbeat](aegis-max-notifications.md).
The notification worker remains independent. The watcher has no broker,
trading, journal, device subscription or recovery interface.

## Private observation

Allow only the configured canonical HTTPS origin on port 8444 below
`.ts.net`. Fetch only `/alerts.json` using GET. Let the existing Tailscale
route supply its own identity. Never add a login, cookie or identity header.
Require HTTP 200, JSON with `Cache-Control: no-store`, and at most 4096
bytes of valid UTF-8. Accept the dashboard's compact four-field JSON format.
Check the public sender key's format locally and discard the key.

The monitor samples every 20 seconds. Allow up to 90 seconds of age for
its UTC `updated` time. The original Linux `healthAt` in milliseconds must
be less than four minutes old. Allow at most 30 seconds of clock skew
into the future on either timestamp. Reject absent timestamps, invalid
or repeated issues and the explicit `monitor` or `display` faults. Reject
a broken or regressing view even if the HTTP process is still answering.
A reachable monitor reporting a hold or another recognized trading issue is alive.
The private dashboard and existing owner notifications remain responsible
for the actual incident. A heartbeat grants no permission to trade.

## External reports

Use the [Healthchecks ping API](https://healthchecks.io/docs/http_api/).
A report is one empty HTTPS POST to the fixed host `hc-ping.com`, with
only a canonical lowercase version 4 check UUID in the path. Append
`/fail` only for a failure. During explicit commissioning, POST an
empty `/log` event to each backup check to test connectivity without
signaling success or changing the check state. This cannot arm a new
check or qualify a backup. Disallow arbitrary URLs, paths, methods,
body data and query parameters. No dashboard output leaves the machine.
Treat a report as acknowledged only on HTTP 200 and an `OK` body of at
most 64 bytes including any line ending. This acknowledges receipt at
the service. Test handset and email delivery separately.

Both requests use a seven-second deadline including the response body.
Disable caching and redirects. Never print addresses, identifiers,
response contents or native errors. A rejected request or malformed
response returns a negative result to the caller. No request grants
authority to retry a trading operation.
