# Testudo recovery evidence

Run the offline planning workflow against the pull request merge commit.
Require the local dump and logical restore drill to pass exactly once in
the test report, alongside the inherited deployment and recovery checks.
The drill creates its own throwaway PostgreSQL 16 server on a private
Unix socket, with peer authentication and no network listener. Never
reuse deployment databases, credentials or a TCP test database for that
drill. A missing tool or skipped required drill fails CI.
Require the blank-host continuation exercise as well. It must prove
that the backup can produce the next shadow close after original identity
files are lost, and verify the next backup after another restart.
