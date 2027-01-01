# 5.50 · Portable Roth recovery software

The original recovery kit and the installed 5.4 guest predate the
[reviewed journal](aegis-roth-replay-continuity.md). They can verify the
original seed. They cannot reconstruct a later generation that needs the
new journal. Keep them intact, including all old checksums.

## Independent recovery candidate

Build one ordinary unencrypted Linux tar.gz. Use only the authenticated
5.2 recovery kit as the base. Keep its interpreter, PostgreSQL 16, model
assets, original REVISION and all other original members except the one
known journal module. Take the journal, reviewed-close policy and
rate rule from the same separately reviewed source revision. Pin their
exact bytes in the builder. Add a plain text identification record beside
REVISION. Include no working directory scan, credentials, captured
observations, account data or provider settings. Keep the image-specific
roth_guest.py separate, as the original cold image builder requires.

Use the fixed trusted base as data. Never extract the kit on the Windows
host, update a running guest or modify a prior archive. Reject changed
sources, ambiguous paths, duplicate members and pre-existing output.
Create a new file in private scratch. Verify the complete uncompressed
tar against a separately computed release digest before reporting the
compressed SHA-256 and byte count. This keeps the contents pinned across
compressor versions. Use GNU tar order from the original kit. Preserve
names, types, links, permission bits and payloads. Normalize timestamps,
user and group metadata for reproducibility. Append the reviewed policy,
rate-rule directory and module and provenance record in that order.
On interruption retain any incomplete candidate
for inspection. Never accept one without a successful verification.

Keep the new compressed digest separate from the candidate and verify it
before any use. This kit has **zero approved dates**, including December 31.
A new amendment requires another independently reviewed source and digest.
A kit cannot approve a date or serve as evidence of a market close.

## Build and verify

Use a reviewed Git export with the original LF bytes for the three
modules from `3d97ed2b5225222482ec4c521e25e9648a5f6dfd`. A checkout
that converts them to CRLF will fail verification. Use Python 3.12 in
the release root. Give the builder the original kit and an absent file
in a separate, private local directory. No service account is needed.

```text
python -IB rebuild/aegis_backup/roth_runtime.py /absolute/base/kit.tar.gz /absolute/private/roth550.tar.gz
```

The verified base SHA-256 is
`225f554e3fae4a085926d32d1300cacc45cf927cf3983865c86ee4e68310a5ce`.
The expected decompressed GNU tar contains 12,563 members in 287,979,520
bytes with SHA-256
`b3fe0ab0b0a4a9d609983e6845f6c1a6c144885e825940ff0ac4decdc705c290`.
Retain the reported compressed digest with the release evidence.
Keep this candidate separate from both the production installation
and the NAS. Do not put it in the old image builder's staging path.

## Qualification and release boundary

Prove the exact membership and readback on synthetic files in CI. Verify
the lazy rule import in an isolated interpreter with only the packaged
application code. Require synthetic PostgreSQL reconstruction and detached
projection for December 31, January 4 and January 5, including a cold read
of a 64-book predecessor, 60 voters and rejection of an incorrect roster.
Use a synthetic approval for this test only. Do not change the frozen
boundary, fixed December diagnostic or older PAPER rehearsal.

Before recommending a candidate for installation, compare its entire
inventory to the original and the reviewed source, then run the isolated
recovery tests using the candidate's own software. Retain the result as
offline evidence. No existing installer, boot pin, support manifest,
schedule, market pointer, NAS receipt, broker path or authority changes.
A separate deployment must bind the new digest to a fresh guest and
qualify the full chain of readers and recovery consumers before switching.
A successful boot check of the old guest cannot supply that proof.
