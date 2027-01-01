# Market-only offline debugging on the Dell

Keep diagnostic development separate from the active service. The owner
approved one local export after verification. Ordinary debugging must require
neither elevation nor the service password. Leave UAC, user rights, account
secrets and scheduled execution untouched. Never run development code under
AegisSvc or accept a lab result for trading, backup or publication.

Use a separate reviewed one-time elevated export. Authenticate the original
5.64 release and postflight, verify their pinned refusal and chain including
the December 30 seed and December 31 capture. Use the existing writer window
and recheck the selection and capture before and after copying. Open only
the allowlisted regular market object files referenced by current.json, the
checked 5.33 review.bin and review.json, and current.json itself. Exclude
settings, accounts, orders, personal data, secrets, other histories, tasks,
programs and arbitrary files. Verify source sizes and SHA-256 against that
selection and capture. Do not change any original bytes or permissions.

Create a fresh C:\ProgramData\AegisMarketLab564 on a local volume, protected
against inheritance. Only Administrators and SYSTEM may write it. Only after
all checks pass may the specific interactive owner receive read and traverse
rights. Copy into shared/ and the three flat evidence files at the root,
with a small canonical ASCII lab.json manifest binding the hash of each of
the three files. Reject existing destinations, links, substitutions, partial
or mixed sets. Retain a separate copy of the manifest digest for later use.
No repository tracked snapshots. Fail closed without releasing unverified
output.

Run an unprivileged lab under the existing Ubuntu test identity, separate
from the service guest. Verify the isolated network and filesystem before
staging any actual data there. Expose only the necessary read-only test
runtime, explicitly selected source, and a private scratch area. Do not
mount the Windows drives or contact any provider. Start any needed PostgreSQL
only on private Unix sockets. Enforce the existing offline audit hook. Check
all package and evidence digests, exact membership and the market-only wire,
then require a detached rebuild of the seed and reproduction of the protected
diagnosis. Never copy results back into production. Synthetic qualification
precedes actual export.

The isolated Python entry point takes two arguments from the reviewed
launcher, the external lab.json SHA-256 and the separately authenticated
40-byte 5.65 inventory. Use /market as a read-only mount. Require an
unprivileged isolated interpreter, no bytecode writes, no Windows drive
mounts or WSL interop, only loopback in the private network namespace,
and the portable recovery audit hook. Suppress core dumps and restrict
new files to the current Linux user.

Bind the exact ordered version 1 manifest keys version, current, receipt
and wire to current.json, review.json and review.bin. Enforce the 5.5
object limits, 5.33 wire limits and exact three native members. Stage
only authenticated inputs in a fresh private /var/tmp recovery directory.
Use the archive reader for native-day decoding and the shared-only store
for exact membership. Independently restore the December 30 seed and
compare the full result, including the next session and deadline, to
the held selection. Then require the original December 31 refusal and
the identical 5.65 report. Keep the original HELD input unchanged.
Never publish a lab result. Emit only fixed P566.NN progress markers on
standard error and the exact reproduced inventory on standard output
after cleanup, or a fixed C566.NN failure and nonzero exit.

The exporter reuses the existing inventory host checks through a
context-only branch. It must never dispatch a worker. Require the pinned
5.65 protected package, claim and externally verified completion before
and after copying, with all diagnostic tasks absent. The elevated desktop
identity must match the user who requested the export. Apply explicit
protected administrator and SYSTEM rights to each child at creation.
After verification grant file read and directory traversal to that one
user, granting the root last. Never inherit permissions from ProgramData.

The Linux launcher runs as the existing unprivileged test user. Use
Bubblewrap with an empty environment, new namespaces, no capabilities,
read-only test runtime, source files and market snapshot, a synthetic
identity file, disposable scratch and private /proc and /dev. A preflight
uses an empty read-only market directory to test isolation and a local
PostgreSQL startup with TCP disabled. Reject a failed preflight before
exposing the export to the test process. No interactive shell or service
token is needed. Code-only inputs come from the selected reviewed build.
