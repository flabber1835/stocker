"""Verify the disarmed exercise in isolation from the developer's Roth checkout."""

import ast
from importlib import import_module
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
# This is the offline build contract. Never derive the allowed set by browsing the directory.
SEALED_519 = {
    "broker", "capital", "checkpoint", "dispatch", "execution", "execution_recovery",
    "guard", "guard_journal", "guard_recovery", "inventory", "qualification",
    "sizing", "transition", "vault",
}
MODULES = SEALED_519 | {
    "acquisition", "capacity", "checkpoint_store", "directory", "income", "pacing", "projection", "quiet",
    "daily_fees", "daily_pair", "daily_statement", "order_wire", "quiet_source", "recheck", "reentry", "reentry_orders",
    "posted_close", "income_carry", "reentry_reads", "uncertain",
}


def _dependencies(source):
    # Importing the files alone misses the conditional imports during a compound claim.
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                assert node.level == 1
                if node.module:
                    yield node.module
                else:
                    yield from (item.name for item in node.names)
            elif node.module == "aegis_ira":
                yield from (item.name for item in node.names)
            elif node.module.startswith("aegis_ira."):
                yield node.module.removeprefix("aegis_ira.")
        elif isinstance(node, ast.Import):
            for item in node.names:
                if item.name.startswith("aegis_ira."):
                    yield item.name.removeprefix("aegis_ira.")


def _missing(folder, modules):
    return {(name, dependency) for name in modules
            for dependency in _dependencies((folder / f"{name}.py").read_bytes())
            if dependency not in modules}


def test_old_list_would_miss_deferred_import():
    missing = _missing(ROOT / "aegis_ira", SEALED_519)
    assert {("dispatch", "pacing"), ("execution", "reentry"), ("execution", "capacity")} <= missing
    assert ("execution", "reentry") in _missing(ROOT / "aegis_ira", SEALED_519 | {"pacing"})


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        raise AssertionError("No network in the package check")


def _load():
    sys.addaudithook(_offline)
    stage = Path.cwd()
    # The ordinary package in scratch hides all namespace portions of aegis_ira.
    # The second path supplies the shared stocker_batch, deploy and backup modules.
    sys.path[:0] = [str(stage), str(ROOT)]
    assert "aegis_ira" not in sys.modules
    assert list(import_module("aegis_ira").__path__) == [str(stage / "aegis_ira")]
    for name in sorted(MODULES):
        item = import_module("aegis_ira." + name)
        assert Path(item.__file__).resolve() == stage / "aegis_ira" / f"{name}.py"
    assert {name for name in sys.modules if name.startswith("aegis_ira.")} == {
        "aegis_ira." + name for name in MODULES
    }
    for name in ("stocker_batch", "deploy", "aegis_backup"):
        assert list(sys.modules[name].__path__) == [str(ROOT / name)]
    plan, evidence, _, _ = import_module("aegis_ira.qualification").formation(json.load(sys.stdin))
    evaluate = import_module("aegis_ira.guard").evaluate
    assert evidence.held and not evidence.trading
    assert evaluate(plan, evidence, evidence.observed).stage == "buy"
    conflict = evidence.model_copy(update={"pending_transfer": True})
    assert evaluate(plan, conflict, evidence.observed).stage == "hold"
    with pytest.raises(PermissionError, match="LIVE transport is unavailable"):
        import_module("aegis_ira.broker").live()


def test_isolated_module_set(tmp_path):
    from test_ira_sizing import model

    folder = tmp_path / "aegis_ira"
    folder.mkdir(mode=0o700)
    (folder / "__init__.py").touch()
    for name in MODULES:
        leaf = f"{name}.py"
        shutil.copyfile(ROOT / "aegis_ira" / leaf, folder / leaf)
    assert not _missing(folder, MODULES)
    subprocess.run([sys.executable, "-IB", str(Path(__file__).resolve())], cwd=tmp_path,
                   input=json.dumps(model()).encode("utf-8"),
                   env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}, timeout=45, check=True)


if __name__ == "__main__":
    _load()
