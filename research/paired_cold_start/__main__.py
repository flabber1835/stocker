"""Run isolated comparison stages. No service, execution journal or order access."""

import argparse
import json
import os
from pathlib import Path
import sys

from . import acquisition, control, results, screen


def _record(args):
    if args.output.resolve().is_relative_to(args.root.resolve()):
        raise ValueError("Keep outputs outside sealed inputs")
    if args.arm == "legacy":
        from . import legacy as engine
    else:
        from . import rebuilt as engine
    panel, benchmarks = acquisition.offline(args.root, args.digest)
    digest = args.digest
    scope = dict(stocks=len(panel.stocks))
    if args.screen_actions:
        panel, digest, scope = screen.action_sample(panel, args.digest)
    print(json.dumps(dict(digest=digest, scope=scope), sort_keys=True), file=sys.stderr, flush=True)

    def traced():
        for index, row in enumerate(engine.run(panel, benchmarks, digest), start=1):
            if index == 1 or index % 10 == 0 or index == 127:
                print(args.arm, index, row["session"], file=sys.stderr, flush=True)
            yield row

    results.record(args.output, panel.days[299:], digest, traced(), engine=args.arm)
    return dict(completed=args.arm, digest=digest, scope=scope, sessions=len(panel.days) - 299)


def _compare(args):
    days, _ = acquisition.axis()
    report = results.compare(args.legacy, args.rebuild, days[299:], args.digest)
    report["native_status"] = report.pop("status")
    try:
        audit = control.compare_controller(report["daily"])
        changes = audit["changes"]
        audit.update(status="different" if changes else "matched", differences=len(changes),
                     first_difference=changes[0]["session"] if changes else None)
        report["controller"] = audit
    except (KeyError, ValueError, TypeError):
        # Preserve the native comparisons but never count a failed control as a pass.
        report["controller"] = dict(status="incomplete")
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(report, f, allow_nan=False, sort_keys=True, separators=(",", ":"))
    public = {k: v for k, v in report.items() if k not in ("daily", "controller")}
    public["controller"] = {k: v for k, v in report["controller"].items() if k != "changes"}
    return public


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("record")
    run.add_argument("arm", choices=("legacy", "rebuild"))
    run.add_argument("root", type=Path)
    run.add_argument("digest")
    run.add_argument("output", type=Path)
    run.add_argument("--screen-actions", action="store_true", help="Secondary restricted study only")
    run.set_defaults(call=_record)
    compare = commands.add_parser("compare")
    compare.add_argument("legacy", type=Path)
    compare.add_argument("rebuild", type=Path)
    compare.add_argument("digest")
    compare.add_argument("output", type=Path)
    compare.set_defaults(call=_compare)
    args = parser.parse_args(argv)
    if any((p / acquisition.cold.SEAL).exists() for p in args.output.resolve().parents):
        raise ValueError("Keep outputs outside sealed inputs")
    result = args.call(args)
    print(json.dumps(result, sort_keys=True))
    return 2 if result.get("controller", {}).get("status") == "incomplete" else 0


if __name__ == "__main__":
    raise SystemExit(main())
