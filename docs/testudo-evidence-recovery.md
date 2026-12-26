# Testudo observation recovery

Include the independent `testudo_evidence` schema in the research
dump whenever it exists. Acquire the existing journal lock through its
read-committed connection. Hold that lock while a second read-only
connection exports one repeatable-read snapshot of the
research journal and observations. Use that same snapshot for validation
and the logical dump. Require the expected table, immutability function
and enabled statement trigger, and refuse additional relations or
procedures. Verify the complete observation under its dated receipt,
including reconstructed-day approval when applicable.

Keep a SHA-256 per date over the observation date, receipt hash, record
digest and compressed bytes in the existing sealed recovery metadata.
The next daily export compares these against the preceding externally
pinned recovery map inside PostgreSQL. Reject removed or changed rows,
and fully decode every new observation, including late arrivals. Reuse
an unchanged row only under its trusted pin. Restore fully decodes all
observations. Require every matching receipt in the separate capture
index to agree with the stored receipt. Captures can
run ahead of the independent writer and the trading simulation. Never
require a market close or a decision for each preserved observation.
A present but empty observation store has an empty map. Generations
from before this store existed have neither the schema nor this map.
Run the daily observation writer before backup. A same-day retry with
unchanged close and captures reuses the sealed generation. Observations
imported after sealing enter the next generation.

The independent database can preserve an observation with no original
file in the export. This does not waive file retention. Never discard a
previously sealed capture, the current journal's boundary receipt, or
files required by the collector. Missing required files still need
manual recovery before a subsequent full generation can be published.

Use the existing owner-authorized manual blank-host restore only. Check
the recovered schema and every record against the independent generation
pin, recovery metadata and restored capture index before publishing the
destination. Reject missing, unexpected or altered observations. Discard
the two disposable databases on any error. Preserve the source, original
trading-disabled status and existing journal admission checks. There is
no automatic restore, broker access or change to a running instance.
