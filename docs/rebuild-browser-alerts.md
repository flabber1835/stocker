# Optional Caesar’s Palace notifications

Keep the dashboard independent of notifications. The app remains
read-only. The operator can opt in or turn off notifications on each
device at the bottom of the page. Never request permission, subscribe
or replay alerts on page load. The first subscription starts with
future events. Delivery and deduplication belong to the server.

When push is supported, inspect the existing registration and fetch
`/alerts.json` once. A 404 disables enrollment. The response contains
the public application server key in base64url form. For an existing
device, check status once. An explicit enable action requests browser
permission and creates a root registration only if needed. Use
`/alerts/subscribe`, `/alerts/status` and `/alerts/unsubscribe` with
same-origin JSON POSTs containing only the browser subscription's
`toJSON()` projection. Expect a boolean `subscribed` result. Never
put the subscription or endpoint in the URL, UI or logs.

Keep the local opt-out control available when the server is disabled
or unreachable. Revoke the browser subscription first, then try to
remove its server record. Show an incomplete cleanup without falsely
claiming that the server confirmed it. A failure to revoke locally
requires the operator to check browser permission settings.

Use `/worker.js` at root scope. Accept only a problem, resolution or
confirmed fill with an opaque event tag. Render a fixed generic message
under the app title. Never render received text, symbols or balances.
A tap opens or focuses the root page. The worker has no fetch handler
and never stores an offline copy of the dashboard.
