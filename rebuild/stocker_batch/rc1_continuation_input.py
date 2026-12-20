"""Prepare a private, read-only preview after a verified ordinary PAPER opening."""

import argparse
from datetime import date
import json
from pathlib import Path
from uuid import UUID

from . import rc1_auto_open, rc1_paper_inputs, rc1_private_input
from .planning import adjacent_sessions, closing_calendar
from .rc1_budget import limited


def _build(db, client, planning, pins):
    if client.account_id != pins.paper:
        raise ValueError
    day, close = rc1_auto_open.window(pins)
    with limited(client):
        preview = rc1_auto_open.continuation(db, client, planning, pins, day, close, rc1_paper_inputs.build)
    if preview is None or rc1_auto_open.window(pins) != (day, close):
        raise ValueError
    return preview


def run(close, pins, output):
    def validate(data):
        paper, shadow, bill = (UUID(data[key]) for key in ("paper", "shadow", "bill"))
        if (data != dict(paper=str(paper), shadow=str(shadow), bill=str(bill))
                or len({paper, shadow, bill}) != 3 or not all(x.int for x in (paper, shadow, bill))):
            raise ValueError
        _, opening = adjacent_sessions(closing_calendar(close), close)
        return rc1_auto_open.Mandate(paper, shadow, bill, opening, opening)

    return rc1_private_input.prepare(pins, output, validate, _build, "RC1_CONTINUATION_INPUT_UNAVAILABLE")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("close", type=date.fromisoformat)
    parser.add_argument("pins", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    result = run(args.close, args.pins, args.output)
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] != "prepared")


if __name__ == "__main__":
    raise SystemExit(main())
