# Aegis Max unencrypted backup format

The backup producer prepares a private, quiescent Linux directory containing
only the intended recovery files. Save the existing data frame directly as
an `.aegis` file. Both the payload and index are readable without a key.
Linux staging directories and restore parents are 0700 and owner-controlled.
Use canonical absolute paths. No links are allowed.

## Sealing

Frame the contents with the ASCII header `AEGIS-BACKUP/1` and LF. Concatenate
regular file contents in sorted relative path order. Append a compact ASCII
JSON array of rows containing path, byte count and lowercase SHA-256 for
each entry in that same order, including directories with two nulls. Finish
with the manifest length in eight unsigned big-endian bytes. Reject repeated
paths, unsafe components, missing parent rows, other file types and extra
bytes. Limit the tree to 100,000 entries, 16 GiB of payload, a 32 MiB index,
and paths of at most 512 ASCII characters in 32 components. Retain empty
directories. Never include ownership, permissions or executable metadata
in the manifest. Restored files are 0600 and directories 0700.

Build the frame in 0700 Linux scratch space before staging a copy in a
private Linux directory or the fixed, ACL-checked Windows stage. Only the
Windows runner can validate the Windows ACLs and must do so before transfer.
The destination filesystem must support hard links.
Sync that file and publish with a single exclusive link, never replacing a
prior archive. Return the archive SHA-256 for the caller's independent
record. Storage, retention, copy verification and recovery drills belong to
the caller.

## Sterile verification

Require a trusted expected digest from outside the archive. A digest
supplied by the archive holder alone does not authenticate the data.
Copy the bounded input into private Linux scratch space and verify the
digest of that very copy before unpacking. Check the full manifest,
lengths and hashes. Create a fresh exclusive
destination directory. Discard it on failure and never consume it until
verification has returned successfully. Use a new destination for every
attempt, including after an interruption. There is no in-place restoration,
database connection, service activation or trading permission in this step.
