# Aegis Max backup transport over SMB

This Windows step copies one completed, unencrypted archive. It has no broker,
database, restore, pruning or trading authority. Keep the
[local recovery obligations](rebuild-local-backups.md) and the
[independent evidence required for recovery](aegis-max-cold-start.md).
A failed transfer must leave the local backup available and raise an alert.
A successful transfer alone does not qualify a restore.

## Destination and protection

The owner designates one existing private UNC directory, such as
`\\nas\AegisMax` or `\\nas\Backups\AegisMax`. The orchestration task must
pin that literal path in private local configuration. Never derive it from an
archive, a remote manifest, a drive mapping or a network search. Trust the
operator to provision a dedicated directory with restricted writers and
without redirects. No installation step here creates or changes a share.

Run as the signed-in Windows owner. Windows manages authentication. Do not
pass credentials, change client policy, elevate the task or connect as guest.
Reject administrative and hidden shares, alternate path syntaxes, unsafe
components and reparse points below the share.

Use a read-only handle to the exact destination directory. Read
[FileRemoteProtocolInfo](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_remote_protocol_info)
on that handle and on each remote file handle before transferring data.
Require structure version 2 or later, SMB 3 or newer and an online non-loopback
connection with SMB encryption. A preexisting signed-only connection would
send the unencrypted portfolio over the network, so refuse it before sending
data. Accept encrypted connections with or without the separate signing
flag. Report the two flags separately.
Use [WNetGetUserW](https://learn.microsoft.com/en-us/windows/win32/api/winnetwk/nf-winnetwk-wnetgetuserw)
for the exact server and share in the caller's logon session while the
handle is open. Reject absent or guest identities, unsupported connections
and any change of identity, dialect or protection during the operation.
Never log the account name. No machine-wide connection inventory or
administrative CIM access is needed. If the Windows APIs or the local
interop compiler are unavailable, stop without weakening the checks.

The Windows runner may establish a missing nonpersistent connection for
the exact share. Before each probe, publish and fetch, compare the
authenticated principal with the private destination pin. The standalone
transport expects the caller to have established a protected connection.

Anyone with read access to the staged file, the NAS copy or a partial copy
can read portfolio data. Restrict access to all three. Require the
[Linux archive format](aegis-backup-envelope.md) on both publish and fetch.
Check for the exact ASCII header `AEGIS-BACKUP/1` followed by LF, space for
at least an empty JSON index and the eight-byte footer, and the Linux size
limit. Reject legacy `.gpg` generations. Require an independently supplied
SHA-256. The Linux drill verifies the manifest and the recovery contents.

## Windows interface

Run `rebuild/aegis_backup/smb.ps1` on Windows PowerShell 5.1 or PowerShell 7.
Use an existing private staging directory on a local fixed drive. Restrict
its ACL and staged file access to the owner, SYSTEM and Administrators.
Keep a trusted copy of the archive name and SHA-256 away from the NAS.

```powershell
& $transport -Mode Probe -Share $destination
& $transport -Mode Publish -Share $destination -File $sealed -Name $name -Digest $sha256
& $transport -Mode Fetch -Share $destination -File $newLocalFile -Name $name -Digest $sha256
```

* Probe creates a unique disposable test object, flushes, closes and reads
  it back, then renames and checks it again. Only this invocation's verified
  test object may be deleted. Cleanup failure fails the probe.
* Publish requires a unique UTC name such as
  `aegis-20261229T234501Z-dabc394dd0daca4f.aegis`. Use 16 to 64 lowercase
  hexadecimal digits after the timestamp. Verify the local archive
  against the supplied SHA-256 before sending any archive bytes.
* Fetch accepts the exact selected name and trusted digest. It writes a
  new local file for a separate Linux drill. Preserve at least one GiB
  of free local space. Never select the latest file
  by discovery, trust a checksum from the share or replace an existing file.

Write to a new random partial file in the destination directory. Bound the
copy by the original size and require an exact end of file. Flush to disk,
close and read back its length and SHA-256. Buffer sequential reads
in 1 MiB blocks to avoid a network round trip for every small hash read
on Windows PowerShell. Independently read both the temporary and published
files in full and recheck the length at EOF. The same-directory rename
to a previously unused `.aegis` name is publication. Verify the named file
again before returning success. A partial file never qualifies. A dropped
connection during or after rename leaves the outcome uncertain. Keep all
previous generations and ambiguous files, preserve the independent digest,
and inspect or fetch the exact named generation before deciding what to
retry. No cleanup, rotation or recovery action is implicit in a failure.

Return one JSON result with `mode`, `name`, `bytes`, `sha256`, `dialect`,
`signed` and `encrypted`. The last two flags describe the SMB connection.
Archive contents are unencrypted even when `encrypted` is true.
Probe returns no archive name or hash. Fail with
a terminating error without printing paths, identities or native
diagnostics. Have the task bound the execution time independently of any
SMB timeout. A timed-out copy has no transfer acknowledgement. Separate
on-host qualification must exercise the designated NAS, Windows logon,
permissions, storage durability and isolated restore. The offline script
`test_smb.ps1` uses temporary local files and a fake endpoint only.
