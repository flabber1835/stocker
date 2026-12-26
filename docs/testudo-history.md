# Testudo offline research history

Keep one portable SQLite file in a private research directory. PostgreSQL
remains authoritative for the operational journals. This file has no role in
trading, restoration of an account, approval of a release or data collection.
It holds the inputs and reference results for offline replay. Reading a saved
outcome is distinct from recomputing it with the separately qualified strategy.
Archived programs are inert evidence. Never execute them from this database.

## Storage contract

Keep input bytes under their original relative names, including compressed
data, with one immutable content object per SHA-256. Stream inputs into bounded
chunks and check the source digest and length before committing. Store the
original receipt, session results and provenance. Distinguish sessions with
archive eligibility from the separately adopted reconstruction. Subsequent
observations may be labelled native or reconstructed. A native observation
does not certify the previous reconstruction.

Build in a private temporary file, verify it and publish without replacing an
existing destination. Retain the printed logical SHA-256 outside the database.
It identifies the complete sorted inventory, object lengths and hashes, and
all dated results. A reader requires this independent pin in a consistent
read-only transaction. It validates each requested object before returning it.
Full verification also checks database integrity, references and all bytes.
The OS and private directory provide access control. The digest detects
changes relative to a trusted reference. It does not establish source quality.

For a future daily import, pass a later ISO session date, the outcome, evidence
names and raw bytes to `append_day` with the previous external pin. Names are
scoped under `daily/YYYY-MM-DD/`. The writer takes an exclusive writer slot,
checks the prior logical pin, inserts the day and evidence atomically and
returns a replacement pin. It never updates or deletes older evidence. Keep
each new pin outside the database and verify periodically. The caller owns
calendar completeness and provenance, including marking missing or estimated
sessions. No automatic job or broker access is part of this import.

## Adopted 2016 input set

Import only the reviewed `prior_wide` baseline, its receipt-linked files,
the inert research instrumentation and its indexed evidence. The approved
archive manifest supplies the named ZIP members. Include raw observations
from 2005 through 2026, metadata, action terms, adjusted arrays, ranking
windows and benchmark inputs. Preserve both the original and revised datasets.
The approved inventory contains 377 named objects totalling 5,509,401,823
bytes. Budget at least 7 GB of free space on the physical host.

The reference series has 2,761 dates from 2016-01-04 through 2026-12-24.
Eligibility comes from the archive through 2026-07-31. The following 102
sessions are a reconstruction. Never describe these as provider-verified.
The fixed initial database digest was derived separately from the approved
archive index, research evidence, baseline receipt and ordered session rows.
A changed outcome or incomplete source set cannot publish under this profile.

From `rebuild/`, choose a new file in a private directory outside the
checkout and installed release. Use the source archive and research directory
only during import. Then verify on a host with no original inputs.

```text
python3 -IB tools/testudo_history.py build DATABASE ARCHIVE RESEARCH
python3 -IB tools/testudo_history.py verify DATABASE SAVED_SHA256
```

`History(database, saved_sha256)` is a context manager. Read named inputs
using `history.read("scratch/...")`, `history.read("evidence-2016-v2/...")`
or `history.read("baselines/...")`. The reader materializes one requested
object in memory. Use `history.session("2016-01-04")` to inspect the
indexed result with the original cash string, lots, model value and available
diagnostics. The approved strategy revision and its dependencies remain
separately installed software.
