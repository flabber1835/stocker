# Private display service

Keep the Dell web process independent of Ubuntu and of execution. Use Node 24
on Windows under a restricted account that can read the installed presentation
assets and one private local JSON snapshot. No broker keys or SQL settings.
Configure an absolute STOCKER_MOBILE_VIEW path outside the web and release
folders. Only serve a complete, current, schema-checked projection. Refuse an
unavailable snapshot with HTTP 503. Do not cache reports or log requests.

Use a dedicated HTTPS origin on the private tailnet, with [Tailscale
Serve](https://tailscale.com/docs/features/tailscale-serve) proxying to
127.0.0.1:8185. Set STOCKER_MOBILE_ORIGIN to its exact HTTPS origin without a
trailing slash and STOCKER_MOBILE_LOGIN to the owner's Tailscale user login.
Restrict the tailnet policy to the operator. No Funnel, public ingress,
untrusted local users or second proxy. The forwarded identity is meaningful
only behind the trusted local proxy on a trusted host. Do not reuse the
existing dashboard origin.

After a separate deployment decision, start with
`node rebuild/mobile/server.mjs`. The checkout installs no process or route.
The server knows only the listed UI assets and the sanitized report. There
is no trading command interface. Failure must have no effect on collection,
trading, review, recovery or backup. The standalone report remains available
locally when the mobile server is offline.

For optional alerts, see the [private notification settings](rebuild-alert-dispatch.md).
