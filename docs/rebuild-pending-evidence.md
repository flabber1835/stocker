# Binding an unpriced cash group

Under the [confirmed-value policy](rebuild-pending-dividends.md), a
pending record identifies an observed cash-only event. Its source rows
are evidence, never pricing authority. Require a matched listing, one
asset and CUSIP, one record and ex-date, at least one foreign flag,
ordinary cash terms and positive reported rates. A conflicting domestic
flag on a second observation disables recognition. Reject special or
due-bill combinations, bad dates and reused observation IDs. Preserve
precision and exact source fingerprints. Never group across sessions.

Validate independently acquired raw and dividend-adjusted price bars
using the existing price scale checks. Retain a digest of those inputs.
Only a possible positive adjustment can enter this path. The original
strict gross, precision and proper subset tests must all pass before a
notice can support a later confirmation. Preserve all observations
even when the group fails those amount tests. Mark the group ineligible
for automatic recognition if observations overlap at reported precision.
That flag cannot release money. Later recognition also requires
independently confirmed final terms and an unspent prior right.

An ambiguous group requires a reviewed correction for recognition.
The pending reader does not change old economic amounts or grant itself
permission to repair a sealed price series. The original capture remains
the authority for reconstructing a review. The new types alone authorize
neither a market transition nor any account credit.
