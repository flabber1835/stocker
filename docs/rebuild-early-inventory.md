# Prepare the dated inventory ahead of the evening window

Stage an optional 12:30 New York weekday user timer for the existing shadow
identity. The inventory-only command accepts exchange sessions from 12:30
until 16:16. It observes dated listings and classifications only. It cannot
run a review, open or publish a portfolio. Keep the 16:16 evening fallback,
which reuses a sealed inventory. Keep each timer optional and uninstalled.

Allow three hours for first population at the configured free request rate.
Use the existing bounded retries for transport errors, throttling and server
unavailability. Reject access denial, malformed responses and permanent API
errors immediately. Log only safe reason codes.
