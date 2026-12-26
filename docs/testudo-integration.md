# Testudo integration

Testudo starts from the unchanged rebuild commit 372026ff0c945dce499500eb1f67dab5fc46b4d1. All further Testudo changes go through reviewed feature pull requests to testudo. Keep the original implementation directory name and both existing offline jobs. The branch filter must include testudo so the first pull request and all later pull requests exercise identical tests and coverage requirements.

Use a separate installation, service user, database, backups and account. Never use the running rebuild as the workspace, runtime dependency or fallback account. Changes here do not authorize any order.
