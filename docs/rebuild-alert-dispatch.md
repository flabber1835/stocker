# Optional notifications

Opt in at deployment with STOCKER_PUSH_DATABASE, a private absolute SQLite
path outside the release and separate from the snapshot. Leave it unset
to disable push entirely. Provide STOCKER_PUSH_CONTACT (mailto), the
base64url STOCKER_PUSH_PUBLIC and STOCKER_PUSH_PRIVATE via private runtime
configuration. Retain one stable VAPID key pair for this origin. Never copy
keys into the snapshot or the code. The server exposes the public key only
to the configured user. Only same-origin JSON device enrollment, removal and
status requests can change or inspect subscriptions. There is no push test
endpoint. The phone handles permission and revocation.

Keep the document's no-referrer policy. For these three POSTs only, set
the referrer to the application root and the policy to same-origin. This
lets WebKit identify the requesting origin without forwarding the page
path or query. Keep redirects disabled and require an exact origin match
on the server. Never accept a missing or null origin.

Validate the display configuration before initializing optional push.
If push setup fails, keep the read-only display available. Add a
notification warning to valid reports, return HTTP 503 for enrollment
and start no delivery worker. Keep error details out of the display and
logs. Restore push by correcting its configuration and restarting the
viewer. Intentionally disabled push remains silent.

After the loopback listener has bound, read the snapshot once a minute.
Queue only changes, with the journal's per-device initial baseline and
bounded retries. A missing or expired report is an incident. Do not start
a second worker while the first is still sending. Delivery cannot delay
the Windows collection task or any Linux operation. A powered-off Dell,
stopped web process or unavailable Internet path cannot guarantee delivery.
After authorization, test a single device enrollment, one synthetic problem
and resolution and a local opt-out on a separate private test origin before
using the real notification keys. This does not require enabling trading.
