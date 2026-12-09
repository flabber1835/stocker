#!/usr/bin/env python3
"""Deterministic, complete module partitions for the Sentinel CI test lens."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

GENERAL_SHARDS = 8
ROLLING_SHARDS = 5
CURRENT_LANES = {
    'sentinel-current-workflow': 'tests/sentinel/test_current_operational_workflow.py',
    'sentinel-current-process-recovery': 'tests/sentinel/test_current_process_recovery.py',
}
AUTOMATION = frozenset({
    "test_callback_authority_observer.py",
    "test_callback_heartbeat_connection_owner.py",
    "test_activation_startup_contention.py",
    "test_automation_clock_sampling.py",
    "test_close_backup_retry.py",
    "test_closing_data_notifications.py",
    "test_close_scheduling_root_causes.py",
    "test_database_startup_recovery.py",
    "test_execution_entry_backup.py",
    "test_idle_leader_progress.py",
    "test_parked_automation.py",
    "test_automation_parked_backup.py",
    "test_automation_parked_refusals.py",
    "test_automation_generation.py",
    "test_automation_composition.py",
    "test_automation_worker_source_recovery.py",
    "test_automation_service.py",
    "test_opening_execution_diagnostics.py",
    "test_issue_201_automation_financial_grade.py",
    "test_automation_p1_continuity.py",
    "test_automation_safety_seams.py",
    "test_automation_process_contracts.py",
    "test_automation_service_fault_paths.py",
    "test_reboot_outage_recovery.py",
    "test_source_completion_wake.py",
})
SPECIAL = AUTOMATION | frozenset(Path(name).name for name in CURRENT_LANES.values()) | frozenset({
    "test_source_seed_warmup.py", "test_runtime_contention.py",
    "test_status_memory.py",
})
DURATIONS = Path(__file__).with_name("sentinel_ci_durations.json")


def load_durations(path: Path = DURATIONS) -> tuple[dict[str, int], int]:
    """Scheduling evidence only; inventory authority remains the exact checkout."""
    def unique_pairs(items):
        if len(items) != len({key for key, _ in items}):
            raise ValueError("duplicate duration manifest key")
        return dict(items)

    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
    if (not isinstance(value, dict) or set(value) != {
            "schema", "source_commit", "junit_sha256", "default_milliseconds", "modules"}
            or value["schema"] != "sentinel.ci-module-durations/1"
            or not isinstance(value["source_commit"], str)
            or re.fullmatch(r"[0-9a-f]{40}", value["source_commit"]) is None
            or not isinstance(value["junit_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", value["junit_sha256"]) is None):
        raise ValueError("invalid source-bound duration manifest")
    default, weights = value["default_milliseconds"], value["modules"]
    if type(default) is not int or default <= 0 or not isinstance(weights, dict) or not weights:
        raise ValueError("invalid positive duration estimates")
    if any(MODULE.fullmatch(name) is None or type(cost) is not int or cost <= 0
           for name, cost in weights.items()):
        raise ValueError("invalid module duration estimate")
    return weights, default


MODULE = re.compile(r"tests/sentinel/test_[a-zA-Z0-9_]+\.py\Z")


def tracked_modules(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", "tests/sentinel/test_*.py"],
        cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    modules = [name.decode("utf-8") for name in result.stdout.split(b"\0") if name]
    if not modules or len(modules) != len(set(modules)):
        raise ValueError("Sentinel test module inventory is empty or duplicated")
    for name in modules:
        path = root / name
        if MODULE.fullmatch(name) is None or path.is_symlink() or not path.is_file():
            raise ValueError("invalid tracked Sentinel test module: " + name)
    return sorted(modules)


def refine_balance(lanes: list[list[str]], estimates: dict[str, int], default: int) -> None:
    """Strict integer-cost descent, preserving complete whole-module ownership."""
    cost = lambda name: estimates.get(name, default)
    totals = [sum(map(cost, lane)) for lane in lanes]
    while True:
        best = None
        for high in range(len(lanes)):
            for low in range(len(lanes)):
                gap = totals[high] - totals[low]
                if gap <= 0:
                    continue
                for outgoing in sorted(lanes[high]):
                    alternatives = ([None] if len(lanes[high]) > 1 else []) + sorted(lanes[low])
                    for incoming in alternatives:
                        delta = cost(outgoing) - (0 if incoming is None else cost(incoming))
                        if not 0 < delta < gap:
                            continue
                        gain = 2 * delta * (gap - delta)
                        candidate = (-gain, high, low, outgoing, incoming or '', delta)
                        if best is None or candidate < best:
                            best = candidate
        if best is None:
            break
        _, high, low, outgoing, incoming, delta = best
        lanes[high].remove(outgoing)
        lanes[low].append(outgoing)
        if incoming:
            lanes[low].remove(incoming)
            lanes[high].append(incoming)
        totals[high] -= delta
        totals[low] += delta
    for lane in lanes:
        lane.sort(key=lambda name: (-cost(name), name))


def plan(modules: list[str]) -> dict[str, tuple[str, ...]]:
    if (GENERAL_SHARDS, ROLLING_SHARDS) != (8, 5):
        raise ValueError("incomplete reviewed family shard inventory")
    if not modules or len(modules) != len(set(modules)):
        raise ValueError("Sentinel test module inventory is empty or duplicated")
    if any(MODULE.fullmatch(name) is None for name in modules):
        raise ValueError("invalid Sentinel test module path")
    general = [name for name in modules if Path(name).name not in SPECIAL
               and not Path(name).name.startswith("test_rolling_")]
    rolling = [name for name in modules if Path(name).name.startswith("test_rolling_")]
    if len(general) < GENERAL_SHARDS or len(rolling) < ROLLING_SHARDS:
        raise ValueError("too few Sentinel modules for complete family shards")

    groups: dict[str, list[str]] = {f"sentinel-general-{i}": [] for i in range(GENERAL_SHARDS)}
    groups.update({f"sentinel-rolling-{i}": [] for i in range(ROLLING_SHARDS)})
    estimates, default = load_durations()
    for family, selected_modules, count in (("general", general, GENERAL_SHARDS),
                                            ("rolling", rolling, ROLLING_SHARDS)):
        totals = [0] * count
        for name in sorted(selected_modules, key=lambda item: (-estimates.get(item, default), item)):
            index = min(range(count), key=lambda item: (totals[item], item))
            groups[f"sentinel-{family}-{index}"].append(name)
            totals[index] += estimates.get(name, default)
        refine_balance([groups[f"sentinel-{family}-{i}"] for i in range(count)], estimates, default)

    selected = [name for files in groups.values() for name in files]
    if (any(not files for files in groups.values()) or len(selected) != len(set(selected))
            or set(selected) != set(general) | set(rolling)):
        raise ValueError("Sentinel shard plan is incomplete or overlapping")
    return {lane: tuple(files) for lane, files in groups.items()}


def automation_modules(modules: list[str]) -> tuple[str, ...]:
    """Select the coverage owner from the same registry as shard exclusion."""
    plan(modules)  # Refuse malformed or incomplete inventories before selection.
    selected = tuple(sorted(name for name in modules if Path(name).name in AUTOMATION))
    if {Path(name).name for name in selected} != AUTOMATION:
        raise ValueError("missing registered automation test module")
    return selected


def current_modules(modules: list[str], lane: str) -> tuple[str, ...]:
    """Keep each full current-profile fixture under its own finite worker."""
    plan(modules)
    if not set(CURRENT_LANES.values()).issubset(modules):
        raise ValueError('missing registered current-profile test module')
    if lane not in CURRENT_LANES:
        raise ValueError('unknown current-profile test lane')
    return (CURRENT_LANES[lane],)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--lane", required=True)
    args = parser.parse_args()
    modules = tracked_modules(args.root)
    selected = (current_modules(modules, args.lane) if args.lane in CURRENT_LANES
                else automation_modules(modules) if args.lane == "sentinel-automation"
                else plan(modules).get(args.lane))
    if selected is None:
        parser.error("unknown Sentinel shard lane")
    print("\n".join(selected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
