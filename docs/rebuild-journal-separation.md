# Separate supervised RC1 and generic PAPER journals

RC1 approval, submission and operator recovery use one dedicated PAPER database.
Generic PAPER may use the same database for its own journal and coordinator or
two different generic databases. A connection string cannot establish purpose.

The RC1 provisioner already creates the approvals table as the dedicated
`rc1_paper` role. Recognize that owner even on an empty installation or a
newly provisioned restore. Also recognize existing supervised plans and
recorded RC1 verifications or reviews. For separately initialized empty PAPER
databases, use `init-paper-db --rc1` to reserve one before its first approval.
Otherwise a first supervised approval can reserve a pristine journal in its
own transaction. A generic journal with existing history cannot be converted.

Store the reservation as a fixed PostgreSQL comment on the approvals table.
Leave unrelated comments untouched and refuse a conflicting reservation.
This adds no business records, columns or tables to the empty journal.
The local data-only restore always recreates the provisioned owner. It does
not transfer arbitrary database comments. A fresh unreserved PAPER database
continues to accept generic work.

Under the account lock, reject a generic close before storing a plan, input
rejection or dispute in an RC1 journal. Once generic plans exist, preserve
the ability to dispute a published session while an opening is underway.
Check the shared coordinator under its review lock before generic approval
or forwarding, including a conflicting approval. Avoid taking a second account
lock on another connection to the same database. Keep dedicated lookup,
verification, dispute review and operator recovery available. No command in
this change enables trading.
