# Shadow Sentinel AI prediction journal

This is an independent research client. Nothing in a release, trading job,
broker adapter, monitor or backup reads it. It never submits an order or
influences an authorization. It needs no second account or trading instance.

## Observation and timing

A separate limited Windows task invokes the local runner. Use the Dell's
Pacific clock for wakeups after regular and early closes, with evening,
overnight and sign-in retries. The authoritative clock is the XNYS calendar
in UTC. Pick only the most recent completed session after a 15-minute delay.
Require its published plan and matching price panel, using a short read-only
transaction on the planning socket. Never start or wait on a trading service.
The collector runs under the existing WSL research user with an empty
environment and a pinned Python path. It returns only calendar times,
Wealth Core shadow weights, pending changes, returns, correlations and
unscaled market measurements. No target exposure, control states, bill
weights, scaled orders, private identities, fills or account balances cross
that boundary. The model gets no connection to the database.

## Forecast

Use a fresh ephemeral Codex CLI call in an empty directory with no prior
thread, local tools disabled where supported, read-only sandbox, no approvals,
no user config and web search for public facts. Allow only search and message
events. Treat web pages as evidence only. Send the sanitized research snapshot
to the signed-in Codex service, never to public search. Record the actual
information time. A delayed run may know news since the close. It is a
pre-open prediction, never a simulated decision at the closing print.

Choose one integer percentage from 0 through 100 of the unchanged Wealth
Core allocation for the next regular opening, with the balance in the bill
sleeve. Confidence expresses a subjective assessment. Use a fixed model,
prompt and output schema. Keep citations, explanation, input snapshot,
prompt and version fingerprints for later examination.

## Storage and comparison

Use private, dated JSON files outside all release and state directories.
Serialize writers, reject late or malformed outputs and insert at most one
prediction per session. No update, delete or replace path. Recheck the UTC
deadline inside the commit with a safety margin. Use a digest chain for
accidental edits, a separate head marker and a status file for failures.
An administrator could modify the journal. Never fill a historical gap with
hindsight. Persist detected gaps within a rolling 65-session calendar, skip retries once a forecast exists and
always leave the trading system independent of research errors.

For later comparison use the same shadow book, next-open execution and
transaction cost assumptions for both controllers. Report coverage and
carry the last AI allocation across misses after its first valid prediction.
Separate model or prompt changes into distinct cohorts. No performance
simulation, trading permission or broker access belongs in this client.

## Dell operation

Install from research/shadow_ai/install.ps1 with absolute paths to Windows
pythonw.exe, the Codex CLI executable, the Linux Python with psycopg and
exchange-calendars, and the Unix planning socket directory. Supply no secrets.
Run the installed program/register.ps1 as the installing Windows user.
The limited task uses S4U by default. Its first invocation checks the reader
and runs a fictitious public SPY probe that never goes in the journal.
The CLI must remain signed in. Check the snapshot interpreter path after
retiring a release. All files stay under LocalAppData/ShadowSentinelAI.

The task checks at 13:42, 14:25, 15:30, 17:10, 19:15, 21:45 and 05:45
Pacific on weekdays and at sign-in. It never wakes the host. Stop accepting
forecasts two minutes before the next regular opening. Check status.json,
verified.json, predictions/ and missed/ for outcomes. The runner validates
the output shape and requires a web search. Review source relevance and
publication timestamps separately before relying on a historical comparison.
Run python -IB -m unittest discover -s research/shadow_ai -v from the root
for the isolated offline tests.
