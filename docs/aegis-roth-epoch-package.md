# Disarmed Roth 5.19 package

This is the installation boundary for [continuous Roth qualification](aegis-roth-continuous.md).
Stage the reviewed offline execution modules in a new, fixed sibling
directory, `C:\ProgramData\AegisMaxRoth519`. The package contains no
credentials, account bindings, launcher, network reader or trading authority.
Installing it leaves 5.15 in service. It does not run a drill, change tasks,
send requests or meet any of the separate LIVE launch checks.

## Trust and publication

Use a clean stage from the reviewed merge. The independent owner launcher
verifies the complete source set and installer scripts against that merge
before importing them, including the existing 5.7 guard installer and its
backup helpers. Compute the expected SHA-256 of the ordered release manifest
from the reviewed bytes, full merge commit and previously confirmed service
SID. Pass these three pins to the administrator invocation. Never take an
expected digest from the installation being verified.

Bind the manifest to 5.19, its 5.15 predecessor revision and a disarmed
qualification mandate. Include each allowed module and the four-byte HOLD
marker by exact name and SHA-256. This manifest grants no trading permission.
Check the existing standard AegisSvc account and require the protected 5.15
directory and its original HELD marker. Keep that marker open for shared
reads only until verification completes. Never inspect secrets or write
into the previous installation.

For a first install, create a restricted sibling stage. Only SYSTEM and
administrators have write access. AegisSvc has read and execute access.
Check permissions, exact file membership and bytes before a same-parent
rename and again after publication. Preserve failed stages. An existing
target is verification-only, including on a repeated install. Reject any
difference without fixing or deleting it. Explicit verification also fails
when the target is absent. The only success result describes disarmed
package readback. Use synthetic fixtures for interrupted writes, altered
files, unsafe permissions, a missing or changing hold and repeat installs.

The [5.30 rotation cutoff](aegis-roth-opening-capacity.md) introduces a
direct dependency from the dispatcher on the offline pacing module. Include
that module in any new package built from these sources. Preserve the
installed 5.19 package as originally sealed and use its original reviewed
sources for verification. Do not install the later payload over it.
