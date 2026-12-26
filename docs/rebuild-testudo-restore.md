# Testudo blank-host recovery

Require explicit owner authorization for a manual host restore or recovery.
There is no automatic restore. Use `deploy.testudo_restore.restore` in the isolated Testudo software
matching the revision in the sealed recovery record. Supply a private
source generation, its independently retained manifest SHA-256, a new
destination under a private directory, two fresh PostgreSQL 16 databases
on a private Unix socket with networking disabled, and the absolute path
to `pg_restore`. Use an offline rehearsal environment with no ambient
PostgreSQL configuration. No original identity file, installed service or
provider access is required. Never point the loader at existing journals.

The loader verifies the sealed source before use and again before publishing
the filesystem result. The destination contains `work/identity.json`, a
fresh empty `work/vault` and the restored `captures` tree. A newly installed
disabled host maps those to its research work directory and state captures
directory. Preserve the original generation and independent pin separately.
Any error invalidates both scratch databases. Provision new ones before a
retry. No recovery step permits broker access or restores trading authority.

CI must demonstrate an empty-host import, fresh listing and capture from
offline provider fixtures, next close identical to uninterrupted replay,
backup, second restore, restart, and rejection of mismatched evidence.
