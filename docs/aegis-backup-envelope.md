# Aegis Max encrypted backup format

The backup producer prepares a private, quiescent Linux directory containing
only the intended recovery files. It supplies a separate recovery passphrase
outside that directory, kept on local Linux storage and independently
escrowed. Never put the passphrase on the NAS. Require an existing owner-only
0600 regular file with one 64-digit hexadecimal line and a single LF.
Generate strong random material separately. The envelope never creates a key.
Local staging directories and restore parents are 0700 and owner-controlled.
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

Use local GnuPG with AES-256 and OCB authenticated encryption, iterated
salted SHA-256 password processing, no compression and a fresh private
home. Supply the validated passphrase on standard input in batch loopback
mode. Disable keyrings, agent autostart and the symmetric passphrase cache.
Check the process exit and machine-readable completion and algorithm records
on both operations. See the GnuPG [passphrase options](https://www.gnupg.org/documentation/manuals/gnupg/GPG-Esoteric-Options.html)
and [output limits](https://www.gnupg.org/documentation/manuals/gnupg/GPG-Input-and-Output.html).
Keep plaintext intermediates in 0700 Linux scratch space. Stage only
complete ciphertext on a destination filesystem that supports hard links.
Sync that file and publish with a single exclusive link, never replacing a
prior archive. Return the ciphertext SHA-256 for the caller's independent
record. Storage, retention, copy verification and recovery drills belong to
the caller.

## Sterile verification

Require a trusted expected digest. Copy and hash the same bounded input
before invoking GnuPG, verify authentication and completion before unpacking
and check the full manifest, lengths and hashes. Create a fresh exclusive
destination directory. Discard it on failure and never consume it until
verification has returned successfully. Use a new destination for every
attempt, including after an interruption. There is no in-place restoration,
database connection, service activation or trading permission in this step.
