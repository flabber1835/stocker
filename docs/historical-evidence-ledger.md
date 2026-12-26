# Historical evidence for offline research

The question for each market close is which facts can be proved as of that
close and which assumptions might change a decision. The research package
has no connection to an account, publisher, service, or trading command.
It never certifies a strategy checkpoint. Keep private inputs and outputs
outside checkout and release directories.

## Storage and trust

Use immutable source files and operator-pinned SHA-256 receipts as the
source of truth. A replaceable SQLite index lets a researcher query them
offline without a database service or credentials. Operational state remains
in Postgres. Build in a private staging directory, validate hashes, database
integrity and session coverage, then publish a new generation atomically.
Retain the previous good generation on failure. Reuse immutable downloads on
restart. Never extract or execute archive members.

Index benchmark sessions, security ID and effective metadata changes,
inclusive classification intervals, actions (both known and effective dates)
and terminal observations. Keep repairs and their source references as
retrospective records. A dated archive label documents the archive's claim.
It alone cannot establish when a vendor first published the label.

Store exchange directories by snapshot with creation time in New York,
publication time and file digest. Check both clocks against the actual
session close, including early closes. Reused and stale directories cannot
supply a fresh listing observation. Store SEC issuer-directory captures by
UTC capture time. A ticker match is an evidence lead, never proof of a
security identifier, issuer continuity, common stock or broker eligibility.
Preserve exchange status, ETF and test flags. Do not infer exclusion from
a deficient listing alone. SEC submission indexes can date filings and
identify documents for review. A filing date alone cannot resolve a
share class. Record conflicting and missing evidence explicitly.

Keep retrospective decisions and admission hypotheses in a different file
from source observations. Never carry a classification beyond its end,
backdate a filing, remap a reused symbol or use future evidence to resolve
earlier uncertainty. Compare the full decision path, including changes to
exposure even where holdings agree. Keep unresolved claims open. New source
observations can be added without overwriting previous evidence.

## Collection

Use bounded, resumable jobs to collect public indexes over HTTPS, cache
content by digest and report missing requests. Throttle requests and stop
on provider refusal. Fetch no account information. Unattended processing
must never promote a candidate or change a release. An operator can repeat
the import after adding dated receipts, with the original inputs retained.
