# Held dashboard upgrade from 5.15 to 5.19

Use the [existing display transition](aegis-roth-corona.md) under the
same 5.5 support installation. The active folder remains `corona`.
Stage the reviewed display as `corona-519` and preserve the exact 5.15
display as `corona-515`. Leave the original rollback and earlier release
folders in place. Only the verified Display job can be disabled, drained
and restarted. Keep the listener, access permissions, service identity,
task definitions, settings, data feeds and trading hold unchanged.

## Release pins

The administrator-owned launcher verifies the reviewed package and
installer before loading any code. Supply the 27 packaged display assets
under `rebuild/aegis_corona/`, and the same 27 names under `previous/`
from the independently retained 5.15 package for commit
`d65ad37f7072f6930d70a7cf7786870baaedd6e8`. Bind each revision separately
in `revision.txt`. Preserve the original 5.5 dispatch pins and the
reviewed support files. The display's `server.mjs` stays distinct from
the support dispatch.

Only the two face and two reel files and the four Palace icon PNGs may
change in the display bundle. Require a different face. Keep the same
authenticated HTTP server, projection, enrollment, worker and key handling.
Never read, copy or rotate push credentials in the installer. Never
subscribe or send a welcome during installation.

## Sequence

Use Windows PowerShell 5.1 with the protected launcher. Pass the new build,
existing 5.5 build, 5.4 proof digest, pinned manifest and step to
`Invoke-RothCoronaInstall` with both `-Pricing` and `-Casino`.

1. Run `CheckPrevious` on the healthy 5.15 display. Reject an outstanding
   transition or an unexpected save or stage. A prior backout can leave
   an exact verified 5.19 stage.
2. Run `Upgrade` and then `Verify`. Require the exact 5.15 rollback
   directory and a healthy 5.19 page. Check a single matching HTML
   reel marker, `515` before the switch or `519` after. Both pages
   retain the 515 JSON refresh protocol, icons, manifest, no-store
   responses and held health checks.
3. Use `Backout` to return to 5.15 and `CheckPrevious` to confirm it.
   Preserve the exact 5.19 assets for inspection. On interruption use
   `Recover` with the same verified package and switches. Require the
   journal's exact version pair, identity and matching directory contents.
   Stop for inspection on any discrepancy.
