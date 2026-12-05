"""Structural regression tests for the decomposed paper lifecycle."""
from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

import sentinel.paper as paper
from tests.support import alpaca_coverage_source as alpaca_coverage
from tests.support.opening_predecessor import predecessor

TEST_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ.get("SENTINEL_REPO_ROOT", TEST_ROOT)).resolve()
RUNTIME_ROOT = Path(paper.__file__).resolve().parents[1]
PACKAGE = RUNTIME_ROOT / "paper"
MODULES = ['model', 'inspection', 'validation', 'cash', 'targets', 'reconciliation_evidence', 'finalization', 'preparation', 'execution', 'recovery']
PUBLIC_OWNERS = {'DEFENSIVE_SYMBOL': 'inspection', 'ExecutionResult': 'model', 'PaperAccountInspection': 'model', 'PaperActivationRefused': 'model', 'PaperRetryableRefused': 'model', 'PreOpenShareUnitAuthorityUnavailable': 'model', 'PreparationResult': 'model', 'build_security_resolver': 'inspection', 'current_paper_plan': 'preparation', 'execute_automated_paper_plan': 'execution', 'execute_paper_plan': 'execution', 'inspect_paper_account': 'inspection', 'prepare_paper_plan': 'preparation', 'recover_automated_paper_cycle': 'recovery'}
SUPPORTED_PUBLIC_ROOT_BINDINGS = {
    'DEFENSIVE_SYMBOL', 'ExecutionResult', 'PaperAccountInspection',
    'PaperActivationRefused', 'PaperRetryableRefused',
    'PreOpenShareUnitAuthorityUnavailable', 'PreparationResult',
    'build_security_resolver', 'current_paper_plan',
    'execute_automated_paper_plan', 'execute_paper_plan',
    'inspect_paper_account', 'prepare_paper_plan',
    'recover_automated_paper_cycle',
}


def test_monolithic_paper_module_was_removed():
    assert not (RUNTIME_ROOT / "paper.py").exists()
    assert PACKAGE.is_dir()
    assert not (PACKAGE / "compat.py").exists()


def test_package_initializer_is_declarative():
    tree = ast.parse((PACKAGE / "__init__.py").read_text(encoding="utf-8"))
    allowed = (ast.Expr, ast.Import, ast.ImportFrom, ast.Assign)
    assert all(isinstance(node, allowed) for node in tree.body)
    assert not any(
        isinstance(node, (ast.Call, ast.FunctionDef, ast.AsyncFunctionDef,
                          ast.ClassDef, ast.If, ast.For, ast.While, ast.With,
                          ast.Try))
        for node in tree.body
    )


def test_package_initializer_imports_only_the_explicit_public_api():
    tree = ast.parse((PACKAGE / "__init__.py").read_text(encoding="utf-8"))
    imports = [
        node for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module != "__future__"
    ]
    assert {node.module for node in imports} == {
        "execution", "inspection", "model", "preparation", "recovery",
    }
    imported_names = {
        alias.name for node in imports for alias in node.names
    }
    assert imported_names == set(paper.__all__)
    assert not any(name.startswith("_") for name in imported_names)


def test_public_operations_have_one_canonical_owner():
    for name, owner in PUBLIC_OWNERS.items():
        module = importlib.import_module(f"sentinel.paper.{owner}")
        assert getattr(paper, name) is getattr(module, name)
    assert tuple(paper.__all__) == ('DEFENSIVE_SYMBOL', 'ExecutionResult', 'PaperAccountInspection', 'PaperActivationRefused', 'PaperRetryableRefused', 'PreOpenShareUnitAuthorityUnavailable', 'PreparationResult', 'build_security_resolver', 'current_paper_plan', 'execute_automated_paper_plan', 'execute_paper_plan', 'inspect_paper_account', 'prepare_paper_plan', 'recover_automated_paper_cycle')


def test_reconciliation_evidence_uses_the_execution_owner_directly():
    evidence = importlib.import_module("sentinel.paper.reconciliation_evidence")
    from sentinel.execution import reconcile as execution_reconciliation

    assert evidence.reconciliation is execution_reconciliation
    assert not hasattr(paper, "reconciliation")
    assert not hasattr(evidence, "ReconciliationResult")
    assert not hasattr(evidence, "expected_book_from_commands")
    assert not hasattr(evidence, "reconcile")
    assert not (PACKAGE / "reconciliation.py").exists()


def _paper_root_violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    paper_aliases: set[str] = set()
    violations: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module == "sentinel":
                for alias in node.names:
                    if alias.name == "paper":
                        paper_aliases.add(alias.asname or alias.name)
            elif node.module == "sentinel.paper":
                for alias in node.names:
                    if alias.name not in SUPPORTED_PUBLIC_ROOT_BINDINGS:
                        violations.append(
                            f"{path.relative_to(RUNTIME_ROOT)}:{node.lineno}: "
                            f"from sentinel.paper import {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sentinel.paper" and alias.asname:
                    paper_aliases.add(alias.asname)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        root_binding = None
        if isinstance(node.value, ast.Name) and node.value.id in paper_aliases:
            root_binding = node.attr
        elif (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == "paper"
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "sentinel"
        ):
            root_binding = node.attr
        if (root_binding is not None
                and root_binding not in SUPPORTED_PUBLIC_ROOT_BINDINGS):
            violations.append(
                f"{path.relative_to(RUNTIME_ROOT)}:{node.lineno}: "
                f"sentinel.paper root access {root_binding}")

    return violations


def test_production_paper_root_access_is_public_api_only():
    violations = []
    for path in sorted(RUNTIME_ROOT.rglob("*.py")):
        if PACKAGE in path.parents:
            continue
        violations.extend(_paper_root_violations(path))
    assert violations == [], "\n".join(violations)


def _import_fingerprint(order):
    script = (
        "import importlib, inspect, json\n"
        + "order = " + repr(order) + "\n"
        + "for name in order:\n"
        + "    importlib.import_module('sentinel.paper.' + name)\n"
        + "import sentinel.paper as paper\n"
        + "names = " + repr(['DEFENSIVE_SYMBOL', 'ExecutionResult', 'PaperAccountInspection', 'PaperActivationRefused', 'PaperRetryableRefused', 'PreOpenShareUnitAuthorityUnavailable', 'PreparationResult', 'build_security_resolver', 'current_paper_plan', 'execute_automated_paper_plan', 'execute_paper_plan', 'inspect_paper_account', 'prepare_paper_plan', 'recover_automated_paper_cycle']) + "\n"
        + "def describe(value):\n"
        + "    module = getattr(value, '__module__', type(value).__module__)\n"
        + "    qualname = getattr(value, '__qualname__', type(value).__qualname__)\n"
        + "    if inspect.isfunction(value) or inspect.ismethod(value):\n"
        + "        detail = str(inspect.signature(value))\n"
        + "    elif inspect.isclass(value):\n"
        + "        detail = 'class'\n"
        + "    else:\n"
        + "        detail = repr(value)\n"
        + "    return [module, qualname, detail]\n"
        + "print(json.dumps({name: describe(getattr(paper, name)) for name in names}, sort_keys=True))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=TEST_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_submodule_import_order_does_not_change_behavior():
    assert _import_fingerprint(MODULES) == _import_fingerprint(
        list(reversed(MODULES)))


def _opening_predecessor(module, raw):
    return predecessor(f"paper/{module}.py", raw)


@pytest.mark.parametrize("module", ["cash", "cash_postings", "execution", "reconciliation_evidence", "validation", "recovery"])
def test_opening_source_refuses_unreviewed_owner(module):
    raw = (PACKAGE / f"{module}.py").read_bytes()
    assert _opening_predecessor(module, raw) != raw
    with pytest.raises(AssertionError, match="unreviewed opening source"):
        _opening_predecessor(module, raw + b"\n")


def test_equivalence_manifest_covers_every_canonical_definition():
    manifest = json.loads(
        (ROOT / "docs" / "paper-lifecycle-equivalence.json").read_text(
            encoding="utf-8"))
    assert manifest["source_sha256"] == 'c14cc619ca19e91b53e3f618543ea782e97f5a87bdde65af6370bd313bd63ffe'
    delta = json.loads((ROOT / "docs" / "production-champion-paper-deltas.json").read_text())
    assert delta["schema"] == "sentinel.production-champion-paper-deltas/1"
    alpaca = delta["alpaca_coverage"]
    assert alpaca["base_revision"] == alpaca_coverage.BASE_REVISION
    assert alpaca["design"] == "docs/operational-work-coordination.md"
    alpaca_definitions = {}
    revisions = delta["definitions"]
    expected = set(manifest["definitions"]) | set(revisions) | {"_require_mutation_backup"}
    actual = set()
    unreviewed = []
    for module_name in MODULES:
        raw = _opening_predecessor(module_name, (PACKAGE / f"{module_name}.py").read_bytes())
        if module_name in alpaca_coverage.PAPER_OWNERS:
            before = alpaca_coverage.paper_predecessor(module_name, raw)
            alpaca_definitions.update(_paper_definition_changes(module_name, before, raw))
            raw = before
        tree = ast.parse(raw)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                actual.add(node.name)
                if node.name == "_require_mutation_backup":
                    # Added after decomposition; executable refusal tests cover
                    # both public and canonical imports and exception classes.
                    assert module_name == "validation"
                    continue
                if node.name in {"_execution_writer", "PaperExecutionEntryBackupBusy"}:
                    assert module_name == {
                        "_execution_writer": "execution", "PaperExecutionEntryBackupBusy": "model",
                    }[node.name]
                    actual.remove(node.name)
                    continue  # The entry/body fault-path tests qualify this operational adapter.
                if node.name in revisions:
                    record = revisions[node.name]
                    assert record["module"] == module_name
                    assert record["historical_ast_sha256"] == manifest["definitions"].get(
                        node.name, {}).get("generated_ast_sha256")
                else:
                    record = manifest["definitions"][node.name]
                if node.name == 'prepare_paper_plan':
                    _restore_preparation_publication_calls(node)
                    writes = [statement.value for statement in ast.walk(node) if isinstance(statement, ast.Expr)
                              and isinstance(statement.value, ast.Call)
                              and ast.unparse(statement.value.func) == 'broker_cash.record_plan_baseline']
                    assert len(writes) == 2
                    for write in writes:
                        option, = [kw for kw in write.keywords if kw.arg == 'return_baseline']
                        assert isinstance(option.value, ast.Constant) and option.value.value is False
                        write.keywords.remove(option)
                    source = ast.dump(node, annotate_fields=True, include_attributes=False)
                    if record['activation_backup_entry']['source_ast_sha256'] != hashlib.sha256(source.encode()).hexdigest():
                        unreviewed.append(f"unreviewed canonical paper definition: {module_name}.{node.name}")
                if module_name == 'cash' and node.name in {'native_fee_plan_continuation', '_cash_authority_or_refuse'}:
                    assert [ast.unparse(item) for item in node.decorator_list] == [
                        'broker_cash.share_membership_observation'
                    ], f"unreviewed cash membership observer: {node.name}"
                    node.decorator_list.clear()
                if node.name == '_validate_broker_grant':
                    _check_broker_grant_frontier_delta(node, record)
                _check_and_remove_opening_projection_delta(node)
                _check_and_remove_backup_gate_delta(node)
                normalized = ast.dump(
                    node, annotate_fields=True, include_attributes=False)
                digest = hashlib.sha256(normalized.encode()).hexdigest()
                if record["generated_ast_sha256"] != digest:
                    unreviewed.append(
                        f"unreviewed canonical paper definition: {module_name}.{node.name}")
    assert actual == expected
    assert alpaca["definitions"] == alpaca_definitions, "unreviewed Alpaca PAPER definition delta"
    assert not unreviewed, "\n".join(unreviewed)


def _paper_definition_changes(module, before, after):
    def definitions(raw):
        return {node.name: hashlib.sha256(ast.dump(node).encode()).hexdigest()
                for node in ast.parse(raw).body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}

    old, new = definitions(before), definitions(after)
    assert old.keys() == new.keys()
    return {name: {"module": module, "before_ast_sha256": old[name], "after_ast_sha256": digest}
            for name, digest in new.items() if digest != old[name]}


def _restore_preparation_publication_calls(node):
    expected = ast.parse('with feed_inputs.pinned(conn, commit=False, reuse_owned=True) as pinned, '
                         'structural_verification.callback(conn):\n    pass').body[0]
    scopes = [scope for scope in ast.walk(node) if isinstance(scope, ast.With)
              and [ast.dump(item) for item in scope.items]
              == [ast.dump(item) for item in expected.items]]
    assert len(scopes) == 1, 'preparation must reuse only the owned publication'
    scope = scopes[0]
    frontier = ast.parse('frontier = feed_inputs.frontier(conn, pinned)').body[0]
    locations = [index for index, item in enumerate(scope.body) if ast.dump(item) == ast.dump(frontier)]
    assert len(locations) == 1, 'preparation frontier must use the pinned publication'
    scope.body[locations[0]] = ast.parse('frontier = feed_inputs.frontier(conn)').body[0]
    scope.items[0].context_expr.keywords.pop()


def _check_and_remove_opening_projection_delta(node):
    """Restore only the six timed phases and two exact projection call scopes."""
    if node.name == '_target_projection_or_refuse':
        assert len(node.body) > 24 and isinstance(node.body[24], ast.Try), (
            'opening projection phase parent changed')
        outer, inner = node.body, node.body[24].body
        markers = (
            (outer, 1, 'state_target'),
            (outer, 4, 'mutable_inputs'),
            (outer, 18, 'action_inputs'),
            (inner, 0, 'unit_projection'),
            (inner, 2, 'policy_resolution'),
            (inner, 5, 'finalization'),
        )
        for statements, index, phase in markers:
            expected = ast.parse(
                f'opening_diagnostics.projection_phase({phase!r})').body[0]
            assert index < len(statements) and ast.dump(statements[index]) == ast.dump(expected), (
                f'opening projection phase moved or changed: {phase}')
        for statements, indices in ((outer, (18, 4, 1)), (inner, (5, 2, 0))):
            for index in indices:
                del statements[index]
    elif node.name == '_execute_current_paper_plan':
        expected_owner = ast.parse(
            'with feed_inputs.pinned(conn, commit=False, reuse_owned=True) as pinned, '
            'structural_verification.callback(conn) as proof_scope:\n    pass'
        ).body[0]
        owners = [candidate for candidate in ast.walk(node)
                  if isinstance(candidate, ast.With)
                  and [ast.dump(item) for item in candidate.items] ==
                  [ast.dump(item) for item in expected_owner.items]]
        assert len(owners) == 1, 'opening projection scope parent changed'
        owners[0].items[0].context_expr.keywords.pop()
        statements = owners[0].body
        readiness, frontier = ast.parse(
            '_readiness_or_refuse(conn, now_et=now_et)\n'
            'frontier = feed_inputs.frontier(conn, pinned)').body
        assert [ast.dump(statement) for statement in statements[1:3]] == [
            ast.dump(readiness), ast.dump(frontier)], (
            'opening frontier must use the current pin immediately after readiness')
        statements[2] = ast.parse('frontier = feed_inputs.frontier(conn)').body[0]
        for index, stage in ((42, 'initial'), (53, 'final')):
            expected = ast.parse(
                f'with opening_diagnostics.projection({stage!r}):\n    pass'
            ).body[0].items[0]
            assert index < len(statements) and isinstance(statements[index], ast.With), (
                f'opening projection scope moved: {stage}')
            wrapper = statements[index]
            assert len(wrapper.items) == 1 and ast.dump(wrapper.items[0]) == ast.dump(expected), (
                f'opening projection scope changed: {stage}')
            assert len(wrapper.body) == 1 and isinstance(wrapper.body[0], ast.Assign), (
                f'opening projection body changed: {stage}')
            assignment = wrapper.body[0]
            assert (len(assignment.targets) == 1
                    and ast.dump(assignment.targets[0]) == ast.dump(
                        ast.Name(id='target_projection', ctx=ast.Store()))
                    and isinstance(assignment.value, ast.Call)
                    and ast.dump(assignment.value.func) == ast.dump(
                        ast.Name(id='_target_projection_or_refuse', ctx=ast.Load()))), (
                f'opening projection call changed: {stage}')
        for index in (53, 42):
            statements[index:index + 1] = statements[index].body


@pytest.mark.parametrize('defect', ('missing_phase', 'moved_phase', 'changed_scope'))
def test_opening_projection_equivalence_witness_rejects_other_deltas(defect):
    module, name = (('execution', '_execute_current_paper_plan')
                    if defect == 'changed_scope' else
                    ('targets', '_target_projection_or_refuse'))
    source = (PACKAGE / f'{module}.py').read_bytes()
    tree = ast.parse(alpaca_coverage.paper_predecessor(module, _opening_predecessor(module, source)))
    node = next(item for item in tree.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name == name)
    if defect == 'missing_phase':
        del node.body[1]
    elif defect == 'moved_phase':
        node.body[1], node.body[2] = node.body[2], node.body[1]
    else:
        owner = next(item for item in ast.walk(node)
                     if isinstance(item, ast.With) and len(item.items) == 2
                     and isinstance(item.items[0].context_expr, ast.Call)
                     and ast.unparse(item.items[0].context_expr.func) == 'feed_inputs.pinned')
        owner.body[42].items[0].context_expr.args[0].value = 'unexpected'
    with pytest.raises(AssertionError, match='opening projection'):
        _check_and_remove_opening_projection_delta(node)


@pytest.mark.parametrize('module,reviewed,unreviewed', [
    ('cash', b'    if state.trade_amendments_applied:', b'    if False:'),
    ('execution', b'if has_native_position_receipts(refreshed_activity):', b'if True:'),
    ('execution', b'opening_diagnostics.projection("final")', b'opening_diagnostics.projection("initial")'),
    ('targets', b'opening_diagnostics.projection_phase("action_inputs")',
     b'opening_diagnostics.projection_phase("unit_projection")'),
    ('targets', b'if live_fractional and retained:', b'if live_fractional:'),
])
def test_current_alpaca_paper_witness_refuses_changed_guard_or_projection(module, reviewed, unreviewed):
    source = (PACKAGE / f'{module}.py').read_bytes()
    source = _opening_predecessor(module, source)
    assert source.count(reviewed) == 1
    with pytest.raises(AssertionError, match='not the reviewed Alpaca successor'):
        alpaca_coverage.paper_predecessor(module, source.replace(reviewed, unreviewed, 1))


@pytest.mark.parametrize('arguments', ['conn', 'conn, unrelated'])
def test_opening_frontier_witness_rejects_repeat_or_unrelated_lookup(arguments):
    source = (PACKAGE / 'execution.py').read_text(encoding='utf-8')
    original = 'frontier = feed_inputs.frontier(conn, pinned)'
    assert source.count(original) == 1
    changed = source.replace(original, f'frontier = feed_inputs.frontier({arguments})', 1)
    node = next(item for item in ast.parse(changed).body
                if isinstance(item, ast.AsyncFunctionDef)
                and item.name == '_execute_current_paper_plan')
    with pytest.raises(AssertionError, match='opening frontier must use the current pin'):
        _check_and_remove_opening_projection_delta(node)


def _check_broker_grant_frontier_delta(node, record):
    """Restore the former call only when its freshly authenticated subject is exact."""
    predecessor = deepcopy(node)
    current, frontier = ast.parse(
        'current = feed_inputs.require_current(conn)\n'
        'frontier = feed_inputs.frontier(conn, current)').body
    positions = [index for index, statement in enumerate(predecessor.body)
                 if ast.dump(statement) == ast.dump(current)]
    assert len(positions) == 1, "broker grant must authenticate its publication"
    index = positions[0] + 1
    assert index < len(predecessor.body) and ast.dump(predecessor.body[index]) == ast.dump(frontier), (
        "broker grant frontier must reuse its current publication")
    predecessor.body[index] = ast.parse('frontier = feed_inputs.frontier(conn)').body[0]
    fingerprint = hashlib.sha256(ast.dump(predecessor).encode()).hexdigest()
    assert fingerprint == record["frontier_reuse_predecessor_ast_sha256"]


@pytest.mark.parametrize('call', ['feed_inputs.frontier(conn)', 'feed_inputs.frontier(conn, prior)'])
def test_broker_grant_frontier_witness_rejects_unbound_subject(call):
    source = (PACKAGE / 'validation.py').read_text(encoding='utf-8')
    original = 'feed_inputs.frontier(conn, current)'
    assert source.count(original) == 1
    node = next(item for item in ast.parse(source.replace(original, call, 1)).body
                if isinstance(item, ast.FunctionDef) and item.name == '_validate_broker_grant')
    record = json.loads((ROOT / 'docs' / 'production-champion-paper-deltas.json').read_bytes())[
        'definitions']['_validate_broker_grant']
    with pytest.raises(AssertionError, match="frontier must reuse its current publication"):
        _check_broker_grant_frontier_delta(node, record)


@pytest.mark.parametrize('definition,owner', [
    ('ExecutionResult', 'model'),
    ('PaperDataIntegrityRefused', 'model'),
    ('_native_fill_integrity_or_refuse', 'reconciliation_evidence'),
    ('_clean_or_refuse', 'reconciliation_evidence'),
    ('_plan_fill_cash', 'cash'),
    ('_cash_authority_or_refuse', 'cash'),
    ('native_fee_plan_continuation', 'cash'),
    ('_fractional_renewal_retry_basis', 'preparation'),
    ('_local_window_resizing', 'preparation'),
    ('prepare_paper_plan', 'preparation'),
    ('current_paper_plan', 'preparation'),
    ('_target_projection_or_refuse', 'targets'),
    ('_instrument_map', 'targets'),
    ('_revalidate_preopen_authority_or_refuse', 'targets'),
    ('_guard_broker', 'validation'),
    ('_market_buy_candidate_or_refuse', 'validation'),
    ('_execute_current_paper_plan', 'execution'),
    ('recover_automated_paper_cycle', 'recovery'),
    ('_validate_automation_grant', 'validation'),
    ('_validate_broker_grant', 'validation'),
    ('_protected_allocation_or_refuse', 'validation'),
    ('_opening_resolution_freshness_or_refuse', 'execution'),
])
def test_paper_delta_registry_rejects_an_unreviewed_canonical_fingerprint(
        tmp_path, monkeypatch, definition, owner):
    docs = tmp_path / 'docs'
    docs.mkdir()
    (docs / 'paper-lifecycle-equivalence.json').write_bytes(
        (ROOT / 'docs' / 'paper-lifecycle-equivalence.json').read_bytes())
    delta = json.loads((ROOT / 'docs' / 'production-champion-paper-deltas.json').read_text())
    delta['definitions'][definition]['generated_ast_sha256'] = 'f' * 64
    (docs / 'production-champion-paper-deltas.json').write_text(json.dumps(delta))
    monkeypatch.setattr(sys.modules[__name__], 'ROOT', tmp_path)
    with pytest.raises(AssertionError, match=f'unreviewed canonical paper definition: {owner}.{definition}'):
        test_equivalence_manifest_covers_every_canonical_definition()


@pytest.mark.parametrize('definition,defect', [
    ('_record_due_fill_interval_or_refuse', 'default'),
    ('_record_due_fill_interval_or_refuse', 'fallback'),
    ('_finalize_due_succeeded_cycle_or_refuse', 'value'),
])
def test_baseline_reuse_witness_refuses_any_other_delta(definition, defect):
    tree = ast.parse((PACKAGE / 'finalization.py').read_text())
    node = next(item for item in tree.body if isinstance(item, ast.AsyncFunctionDef)
        and item.name == definition)
    _check_and_remove_backup_gate_delta(deepcopy(node))
    if defect == 'default':
        node.args.kw_defaults[-1] = ast.Constant(False)
    elif defect == 'fallback':
        block = next(item for item in node.body if isinstance(item, ast.Try))
        block.body[0].test = ast.Constant(True)
    else:
        call = next(item for item in ast.walk(node) if isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name)
            and item.func.id == '_record_due_fill_interval_or_refuse')
        next(item for item in call.keywords if item.arg == 'baseline').value = ast.Name(
            id='account', ctx=ast.Load())
    with pytest.raises(AssertionError):
        _check_and_remove_backup_gate_delta(node)


def _check_and_remove_backup_gate_delta(node):
    """Check exact post-decomposition safety additions against frozen bodies."""
    if node.name == 'prepare_paper_plan':
        # The prior plan-work patch added this exact performance-only scope.
        owner = next(item for item in node.body if isinstance(item, ast.With))
        expected_owner = ast.parse('with journal.writer_lock(conn, **entry_options):\n    pass').body[0]
        assert [ast.dump(item) for item in owner.items] == [ast.dump(item) for item in expected_owner.items]
        extra_import = ast.parse('from sentinel import structural_verification').body[0]
        positions = [i for i, item in enumerate(owner.body)
            if ast.dump(item) == ast.dump(extra_import)]
        assert len(positions) == 1
        at = positions[0]
        scope = owner.body[at+1]
        expected = ast.parse('with feed_inputs.pinned(conn, commit=False) as pinned, '
            'structural_verification.callback(conn):\n    pass').body[0]
        assert isinstance(scope, ast.With)
        assert [ast.dump(item) for item in scope.items] == [ast.dump(item) for item in expected.items]
        scope.items.pop()
        del owner.body[at]
    if node.name == '_record_due_fill_interval_or_refuse':
        assert node.args.kwonlyargs[-1].arg == 'baseline'
        assert ast.dump(node.args.kw_defaults[-1]) == ast.dump(ast.Constant(None))
        node.args.kwonlyargs.pop()
        node.args.kw_defaults.pop()
        expected = ast.parse('if baseline is None:\n'
            '    baseline = broker_cash.load_plan_baseline(conn, plan_id=plan.plan_id)').body[0]
        blocks = [item for item in node.body if isinstance(item, ast.Try)]
        assert blocks and len(blocks[0].body) == 1
        assert ast.dump(blocks[0].body[0]) == ast.dump(expected)
        blocks[0].body = expected.body
    elif node.name == '_finalize_due_succeeded_cycle_or_refuse':
        calls = [item for item in ast.walk(node) if isinstance(item, ast.Call)
            and isinstance(item.func, ast.Name)
            and item.func.id == '_record_due_fill_interval_or_refuse']
        assert len(calls) == 1
        values = [item for item in calls[0].keywords if item.arg == 'baseline']
        assert len(values) == 1
        assert ast.dump(values[0].value) == ast.dump(ast.Name(id='cash_baseline', ctx=ast.Load()))
        calls[0].keywords.remove(values[0])
    operations = {
        "prepare_paper_plan": "paper plan preparation",
        "execute_paper_plan": "paper order execution",
        "execute_automated_paper_plan": "automated paper order execution",
    }
    if node.name in operations:
        expected = ast.parse(
            "_require_mutation_backup(conn, operation="
            + repr(operations[node.name]) + ")").body[0]
        if node.name == "prepare_paper_plan":
            gate = ast.parse(
                'entry_options = {"activation_backup_retry": True} if activation_backup_retry else {}\n'
                '_require_mutation_backup(conn, operation="paper plan preparation", **entry_options)\n'
            ).body
            assert [ast.dump(item) for item in node.body[1:3]] == [ast.dump(item) for item in gate]
            del node.body[2]
        elif node.name == "execute_automated_paper_plan":
            gate = ast.parse(
                'try:\n'
                '    _require_mutation_backup(conn, operation="automated paper order execution")\n'
                'except PaperRetryableRefused as exc:\n'
                '    cause = exc.__cause__\n'
                '    if type(cause) is backup_runtime_authority.BackupIntegrityBusy:\n'
                '        raise PaperExecutionEntryBackupBusy(str(cause)) from cause\n'
                '    raise\n').body[0]
            assert ast.dump(node.body[1]) == ast.dump(gate)
        else:
            assert ast.dump(node.body[1]) == ast.dump(expected)
        del node.body[1]
    elif node.name == "_execute_current_paper_plan":
        outer = next(item for item in node.body if isinstance(item, ast.With))
        expected_owner = ast.parse("with _execution_writer(conn, grant):\n    pass").body[0].items[0]
        assert len(outer.items) == 1 and ast.dump(outer.items[0]) == ast.dump(expected_owner)
        outer.items[0] = ast.parse("with journal.writer_lock(conn):\n    pass").body[0].items[0]
        expected = ast.parse(
            "opening_prices = _opening_resolution_freshness_or_refuse("
            "conn, plan=plan, deployment=binding.identity, now_et=now_et)"
        ).body[0]
        predecessor = ast.parse(
            "_execution_window_or_refuse(plan.effective_session, now_et)"
        ).body[0]
        matches = []
        for parent in ast.walk(node):
            for field in ("body", "orelse", "finalbody"):
                statements = getattr(parent, field, None)
                if not isinstance(statements, list):
                    continue
                for index, statement in enumerate(statements):
                    if ast.dump(statement) == ast.dump(expected):
                        matches.append((statements, index))
        assert len(matches) == 1
        statements, index = matches[0]
        assert index > 0
        assert ast.dump(statements[index - 1]) == ast.dump(predecessor)
        del statements[index]
    elif node.name == "recover_automated_paper_cycle":
        # Reverse the reviewed ordering and scope before comparing the frozen
        # recovery body. Keep its historical fingerprint intact.
        owner = next(item for item in node.body if isinstance(item, ast.With))
        _restore_recovery_observation_order(owner)
        extra = ast.parse('with ExitStack() as proof_scope:\n    pass').body[0].items[0]
        assert len(owner.items) == 2 and ast.dump(owner.items[1]) == ast.dump(extra)
        owner.items.pop()
        expected_scope = ast.parse('recovery_pin = None\n'
            'if dual_mode and feed_inputs.is_rolling(current):\n'
            '    from sentinel import structural_verification\n'
            '    recovery_pin = proof_scope.enter_context(feed_inputs.pinned(conn, commit=False))\n'
            '    proof_scope.enter_context(structural_verification.callback(conn))').body
        at = next(i for i, item in enumerate(owner.body)
            if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name)
                and t.id == 'recovery_pin' for t in item.targets))
        assert [ast.dump(item) for item in owner.body[at:at+2]] == [ast.dump(item) for item in expected_scope]
        del owner.body[at:at+2]
        mirror = [item for item in ast.walk(node) if isinstance(item, ast.With)
            and any(isinstance(v.optional_vars, ast.Name) and v.optional_vars.id == 'mirror_pin'
                for v in item.items)]
        expected_pin = ast.parse('with (nullcontext(recovery_pin) if recovery_pin is not None '
            'else feed_inputs.pinned(conn, commit=False)) as mirror_pin:\n    pass').body[0].items[0]
        assert len(mirror) == 1 and len(mirror[0].items) == 1
        assert ast.dump(mirror[0].items[0]) == ast.dump(expected_pin)
        mirror[0].items[0].context_expr = ast.parse('feed_inputs.pinned(conn, commit=False)').body[0].value
        locks = [call for call in ast.walk(node)
                 if isinstance(call, ast.Call)
                 and isinstance(call.func, ast.Attribute)
                 and isinstance(call.func.value, ast.Name)
                 and call.func.value.id == "journal"
                 and call.func.attr == "writer_lock"]
        assert len(locks) == 1
        expected = ast.parse(
            "journal.writer_lock(conn, recovery_only=True)").body[0].value
        assert ast.dump(locks[0]) == ast.dump(expected)
        locks[0].keywords = []


def _restore_recovery_observation_order(owner):
    if any(isinstance(item, ast.Assign) and any(isinstance(target, ast.Name)
            and target.id == 'native_pending' for target in item.targets) for item in owner.body):
        _restore_cash_pending_observation(owner)
    condition = ast.parse('if dual_mode and plan is not None:\n    pass').body[0].test
    proofs = [(index, statement) for index, statement in enumerate(owner.body)
        if isinstance(statement, ast.If) and ast.dump(statement.test) == ast.dump(condition)]
    assert len(proofs) == 2
    (shadow_at, shadow), (mirror_at, mirror) = proofs
    assert not shadow.orelse and not mirror.orelse
    observations = ast.parse('account = await broker.account_snapshot()\n'
        '_recovery_account_identity_or_refuse(account, binding, grant.broker_account_id)\n'
        'activity_state = await _broker_cash_state_or_refuse('
        'conn, broker=broker, binding=binding, through=clock())').body
    assert [ast.dump(item) for item in owner.body[shadow_at+1:mirror_at]] == [
        ast.dump(item) for item in observations]
    guard = [index for index, statement in enumerate(owner.body)
        if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Name) and statement.value.func.id == '_guard_broker']
    assert len(guard) == 1 and guard[0] < shadow_at
    shadow.body.extend(mirror.body)
    del owner.body[shadow_at+1:mirror_at+1]
    owner.body[guard[0]+1:guard[0]+1] = observations


def _restore_cash_pending_observation(owner):
    """Remove only the documented planless typed cash-observation handoff."""
    expected = ast.parse("native_pending = None\n"
        "try:\n"
        "    activity_state = await _broker_cash_state_or_refuse(conn, broker=broker, binding=binding, through=clock())\n"
        "except NativeActivityPending as exc:\n"
        "    if not (dual_mode and plan is None and exc.reason == 'CASH_AMOUNT_PENDING'):\n"
        "        raise\n"
        "    native_pending, activity_state = exc, None\n").body
    positions = [i for i, item in enumerate(owner.body) if ast.dump(item) == ast.dump(expected[0])]
    assert len(positions) == 1
    at = positions[0]
    assert [ast.dump(item) for item in owner.body[at:at+2]] == [ast.dump(item) for item in expected]
    end = ast.parse('if native_pending is not None:\n    raise native_pending').body[0]
    endings = [i for i, item in enumerate(owner.body) if ast.dump(item) == ast.dump(end)]
    assert len(endings) == 1
    last = endings[0]
    guard = ast.parse('if dual_mode:\n    _dual_mutation_observation_or_refuse(result)').body[0]
    assert last > at and ast.dump(owner.body[last-1]) == ast.dump(guard)
    del owner.body[last]
    owner.body[at:at+2] = expected[1].body


@pytest.mark.parametrize('before,after', [
    ("dual_mode and plan is None and exc.reason == 'CASH_AMOUNT_PENDING'", 'True'),
    ('except NativeActivityPending as exc:', 'except PaperRetryableRefused as exc:'),
    ('native_pending, activity_state = exc, None', 'native_pending, activity_state = None, None'),
    ('raise native_pending', 'return result'),
    ('_dual_mutation_observation_or_refuse(result)', 'pass'),
])
def test_cash_pending_observation_witness_refuses_unreviewed_delta(before, after):
    source = (PACKAGE / 'recovery.py').read_text()
    assert source.count(before) == 1
    node = next(item for item in ast.parse(source.replace(before, after)).body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == 'recover_automated_paper_cycle')
    with pytest.raises((AssertionError, ValueError)):
        _check_and_remove_backup_gate_delta(node)


def test_recovery_observation_witness_refuses_cash_ingestion_before_shadow_proof():
    node = next(item for item in ast.parse((PACKAGE / 'recovery.py').read_bytes()).body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == 'recover_automated_paper_cycle')
    owner = next(item for item in node.body if isinstance(item, ast.With))
    _restore_recovery_observation_order(owner)
    with pytest.raises(AssertionError):
        _check_and_remove_backup_gate_delta(node)


@pytest.mark.parametrize('before,after', [
    ('dual_mode and feed_inputs.is_rolling(current)', 'dual_mode'),
    ('structural_verification.callback(conn)', 'structural_verification.callback(other)'),
    ('recovery_pin = proof_scope.enter_context(feed_inputs.pinned(conn, commit=False, reuse_owned=True))',
     'recovery_pin = proof_scope.enter_context(feed_inputs.pinned(conn, commit=True, reuse_owned=True))'),
    ('nullcontext(recovery_pin)', 'nullcontext(current)'),
])
def test_recovery_scope_witness_refuses_other_wrapper_changes(before, after):
    source = (PACKAGE / 'recovery.py').read_text()
    assert source.count(before) == 1
    node = next(item for item in ast.parse(source.replace(before, after)).body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == 'recover_automated_paper_cycle')
    with pytest.raises(AssertionError):
        _check_and_remove_backup_gate_delta(node)


@pytest.mark.parametrize('before,after', [
    ('structural_verification.callback(conn)', 'structural_verification.callback(other)'),
    ('feed_inputs.pinned(conn, commit=False, reuse_owned=True)',
     'feed_inputs.pinned(conn, commit=True, reuse_owned=True)'),
    ('reuse_owned=True', 'reuse_owned=False'),
    ('frontier = feed_inputs.frontier(conn, pinned)', 'frontier = feed_inputs.frontier(conn, other)'),
    ('if activation_backup_retry else {}', 'if True else {}'),
    ('with journal.writer_lock(conn, **entry_options):', 'with journal.writer_lock(conn):'),
])
def test_preparation_scope_witness_refuses_other_wrapper_changes(before, after):
    source = (PACKAGE / 'preparation.py').read_text()
    assert source.count(before) == 1
    node = next(item for item in ast.parse(source.replace(before, after)).body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == 'prepare_paper_plan')
    with pytest.raises(AssertionError):
        _restore_preparation_publication_calls(node)
        _check_and_remove_backup_gate_delta(node)
