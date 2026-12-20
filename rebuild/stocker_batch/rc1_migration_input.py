"""Prepare a private comparison using a separately reviewed PAPER statement."""

import argparse
import json
from pathlib import Path

from . import rc1_approval, rc1_migration, rc1_paper_inputs, rc1_private_input


def _build(db, client, planning, proof):
    if client.account_id != proof.paper or rc1_approval._journal(db, proof.paper):
        raise ValueError
    return rc1_paper_inputs.build(
        planning, proof.close, client, shadow_account=proof.shadow, migration=proof)


def run(statement, output):
    return rc1_private_input.prepare(statement, output, rc1_migration.Inventory.model_validate, _build,
                                     "RC1_MIGRATION_INPUT_UNAVAILABLE")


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
