"""Prepare a private comparison using a separately reviewed PAPER statement."""

import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import paper_orders, rc1_approval, rc1_issuer_cache, rc1_migration, rc1_paper_inputs


def _prepare(db, client, planning, proof, path):
    if client.account_id != proof.paper or rc1_approval._journal(db, proof.paper):
        raise ValueError
    account, digest = rc1_paper_inputs.build(
        planning, proof.close, client, shadow_account=proof.shadow, migration=proof)
    # The private terminal supplies its own independent account pin.
    with NamedTemporaryFile(dir=path.parent) as temp:
        os.fchmod(temp.fileno(), 0o600)
        temp.write(account.model_dump_json(exclude={"account"}).encode())
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path, follow_symlinks=False)
    return dict(status="prepared", opening=str(account.session), mode=proof.mode, preview_digest=digest)


def run(statement, output):
    blocked = dict(status="blocked", reason="RC1_MIGRATION_INPUT_UNAVAILABLE")
    journal = os.getenv("STOCKER_PAPER_DSN", "")
    planning = os.getenv("STOCKER_PLANNING_DSN", "")
    if (not journal.strip() or journal != os.getenv("STOCKER_PAPER_COORDINATOR_DSN")
            or not planning.strip() or planning == journal):
        return blocked
    try:
        for directory in {statement.parent, output.parent}:
            rc1_issuer_cache._directory(directory)
        if os.path.lexists(output):
            return blocked
        _, data = rc1_issuer_cache._private_json(statement, 64 * 1024)
        proof = rc1_migration.Inventory.model_validate(data)
        result = paper_orders.run_paper_session(journal, _prepare, planning, proof, output,
                                                supervised=True, wait_for_lock=False)
        return result if result.get("status") == "prepared" else blocked
    except (Exception, KeyboardInterrupt):
        # Never echo paths, provider data or connection details.
        return blocked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("statement", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    result = run(args.statement, args.output)
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] != "prepared")


if __name__ == "__main__":
    raise SystemExit(main())
