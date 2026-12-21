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

## Optional company names

Set STOCKER_MOBILE_SEC_CONTACT to the approved SEC contact only on
the private display host to enable an independent bulk directory read.
Use the SEC company tickers and exchanges file, once at startup and
daily thereafter, with a bounded timeout and no redirects. Keep only
unambiguous names in memory for at most three days. Never send tickers,
plans or viewer activity to a provider. Only the displayed symbols may
receive a company label, as plain text. Missing names leave a dash.
Neither publication, health, alerts nor trading depends on this lookup.
The phone makes no third-party requests.

## Local font

Stage the unmodified `fonts/C64_Pro_Mono-STYLE.woff2` from
[Style's C64 TrueType v1.2.1](https://style64.org/release/c64-truetype-v1.2.1-style)
beside `server.mjs` on the Windows display host. Verify SHA-256
`c61ff9e64e3ae6742ec168181d5ee92dc4b570bed77b8a2c70bd4e062a419834`.
Keep this [licensed font](https://style64.org/c64-truetype/license) out of
source control. Use its original filename for private same-origin web
embedding only. There is no external font request at runtime. If the font
is missing, the page falls back to the device's monospace font.
Run `node --test rebuild/mobile/*.test.mjs` on the staged copy to check
the installed font and the display. The font is independent of the Linux
monitor and never needs to be copied into a trading release.
