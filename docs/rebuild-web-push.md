# Optional private Web Push transport

Send only a generic incident, resolution or confirmed-fill signal from the
Dell to a browser that explicitly enrolled. No portfolio, ticker, credentials
or health detail in the payload. A push provider still sees delivery timing.
An offline or powered-off Dell cannot send an alert. A successful provider
response cannot confirm display on the phone.

Use the [web-push library](https://github.com/web-push-libs/web-push) with
per-installation VAPID keys and a private operator contact configured outside
the repository. Keep those keys separate from all trading settings. Permit
only HTTPS endpoints at the supported browser push providers. Reject an
unknown provider. Limit each attempt and expire provider messages after 10
minutes. The durable queue decides retries. Never log subscription URLs,
keys, response bodies or raw provider errors.

Use a separate Windows installation directory. Install dependencies there
with `npm ci --omit=dev --ignore-scripts --no-audit --no-fund` inside mobile.
Do not install dependencies in an immutable Linux release. A disabled
transport requires no installed npm modules. Tests use synthetic
subscriptions and an injected sender and never contact a push service.
