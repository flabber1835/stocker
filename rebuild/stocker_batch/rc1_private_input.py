"""Publish a new private preview file under the dedicated PAPER lock."""

import os
from tempfile import NamedTemporaryFile

from . import paper_orders, rc1_issuer_cache


def _prepare(db, client, planning, build, evidence, path):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        account, digest = build(db, client, planning, evidence)
    # The private terminal supplies its own independent account pin.
    with NamedTemporaryFile(dir=path.parent) as temp:
        os.fchmod(temp.fileno(), 0o600)
        temp.write(account.model_dump_json(exclude={"account"}).encode())
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path, follow_symlinks=False)
    mode = account.migration.mode if account.migration else "continuation"
    return dict(status="prepared", opening=str(account.session), mode=mode, preview_digest=digest)


def prepare(source, output, validate, build, reason):
    blocked = dict(status="blocked", reason=reason)
    journal = os.getenv("STOCKER_PAPER_DSN", "")
    planning = os.getenv("STOCKER_PLANNING_DSN", "")
    if (not journal.strip() or journal != os.getenv("STOCKER_PAPER_COORDINATOR_DSN")
            or not planning.strip() or planning == journal):
        return blocked
    try:
        for directory in {source.parent, output.parent}:
            rc1_issuer_cache._directory(directory)
        if os.path.lexists(output):
            return blocked
        _, data = rc1_issuer_cache._private_json(source, 64 * 1024)
        result = paper_orders.run_paper_session(journal, _prepare, planning, build, validate(data), output,
                                                supervised=True, wait_for_lock=False)
        return result if result.get("status") == "prepared" else blocked
    except (Exception, KeyboardInterrupt):
        # Never echo paths, provider data or connection details.
        return blocked
