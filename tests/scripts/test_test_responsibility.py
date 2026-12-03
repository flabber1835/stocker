"""Falsifiers for permanent test ownership and merge authority."""
from __future__ import annotations

import ast
from copy import deepcopy
import json

import pytest

from tools.alpaca_harness_mutations import MUTANTS
from tools.test_responsibility_lib import (
    ROOT, canonical_nodeid, incident_named, junit_execution, load_authority, resolve_contracts,
    validate_contract_instances, validate_contract_selectors,
)
from tools.validate_test_responsibility import (
    _promotion_pr_view,
    _declared_test_roots, _global_test_modules, _job_body,
    _require_alpaca_trigger_authority, _require_execution_binding,
    _require_merge_authority, _require_protected_context_uniqueness,
    _require_scope_binding, _workflow_triggers, validate as validate_responsibility,
)
from tools.verify_test_owner_execution import _delegated_required_contracts


def _current_session_workflow():
    return (ROOT / '.github/workflows/production-composition-harness.yml').read_text()


def _require_manual_matrix_rejected(text, projector=_promotion_pr_view):
    refused = False
    try:
        projector(text)
    except AssertionError:
        refused = True
    assert refused, 'unsafe manual matrix borrowed automatic owner execution'


def test_manual_session_projection_keeps_the_ordinary_pr_authority_owner_executable():
    from tools import validate_test_responsibility as responsibility
    projected = _promotion_pr_view(_current_session_workflow())
    body = _job_body(projected, 'composition')
    assert responsibility._unconditional_command_present(
        body, 'python tools/verify_test_owner_execution.py --owner production-composition.authority')
    assert "matrix.campaign == 'current-session'" in body


@pytest.mark.parametrize('change', ['automatic-current-session', 'missing-matrix', 'foreign-job'])
def test_manual_session_projection_refuses_a_different_automatic_matrix(change):
    from tools import validate_test_responsibility as responsibility
    text = _current_session_workflow()
    original = responsibility.CURRENT_SESSION_CAMPAIGN_MATRIX
    assert original in text
    if change == 'automatic-current-session':
        changed = original.replace("&& '[\"smoke\"]'", "&& '[\"current-session\"]'", 1)
        text = text.replace(original, changed, 1)
    elif change == 'missing-matrix':
        text = text.replace('        campaign: '+original, "        campaign: ['current-session']", 1)
    else:
        text = text.replace('  composition:\n', '  unrelated-composition:\n', 1)
    _require_manual_matrix_rejected(text)


def test_unknown_manual_exclusion_condition_cannot_hide_a_disabled_owner():
    from tools import validate_test_responsibility as responsibility
    text = _current_session_workflow()
    condition = "${{ needs.qualification-source.outputs.mode == 'full' && matrix.campaign != 'current-session' }}"
    assert condition in text
    text = text.replace(condition, condition.replace(' }}', ' && false }}'))
    body = _job_body(_promotion_pr_view(text), 'composition')
    assert not responsibility._unconditional_command_present(
        body, 'python tools/verify_test_owner_execution.py --owner production-composition.authority')


def test_removed_manual_matrix_guard_is_detected():
    import inspect
    from tools import validate_test_responsibility as responsibility
    source = inspect.getsource(responsibility._promotion_pr_view)
    guard = 'require(job_id == "composition" and'
    assert source.count(guard) == 1
    namespace = dict(vars(responsibility))
    exec(source.replace(guard, 'require(True or job_id == "composition" and', 1), namespace)
    text = _current_session_workflow()
    original = responsibility.CURRENT_SESSION_CAMPAIGN_MATRIX
    changed = original.replace("&& '[\"smoke\"]'", "&& '[\"current-session\"]'", 1)
    with pytest.raises(AssertionError, match='unsafe manual matrix'):
        _require_manual_matrix_rejected(text.replace(original, changed, 1), namespace['_promotion_pr_view'])


_PERMANENT_FEATURE_MODULES = (
    'test_issuer_admission.py', 'test_issuer_enrollment.py', 'test_issuer_executor_gate.py',
    'test_issuer_funding_namespace.py', 'test_issuer_guarded_gate.py',
    'test_issuer_operational_compatibility.py', 'test_issuer_reference.py',
    'test_issuer_runtime.py', 'test_prepare_shadow_wait.py', 'test_protected_limits.py',
    'test_price_domains.py', 'test_production_decision.py',
)


@pytest.mark.parametrize('name', _PERMANENT_FEATURE_MODULES)
def test_incident_tokens_do_not_capture_permanent_behavior_words(name):
    assert not incident_named('tests/sentinel/'+name)


@pytest.mark.parametrize('name', (
    'test_pr540_recovery.py', 'test_pr_540_recovery.py', 'test_pr-540.py', 'test_pr.py',
    'test_issue286.py', 'test_issue_286_recovery.py', 'test_issue-286.py', 'test_issue.py',
    'test_review540.py', 'test_review_540.py', 'test_review_regressions.py', 'test_review.py',
))
def test_actual_incident_tokens_still_require_a_permanent_behavior_owner(name):
    assert incident_named('tests/sentinel/'+name)


def _incident_ci_diff(monkeypatch, tmp_path, diff):
    from tools import validate_test_responsibility as responsibility
    from tools import verify_test_owner_execution as execution
    monkeypatch.setattr(responsibility, 'git', lambda *args: diff)
    event=tmp_path/'pull-request.json'
    event.write_text(json.dumps({'pull_request':{'base':{'sha':'a'*40}}}))
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'pull_request')
    monkeypatch.setenv('GITHUB_EVENT_PATH', str(event))
    monkeypatch.setattr(execution, '_ensure_git_commit', lambda _: None)
    monkeypatch.setattr(execution.subprocess, 'check_output', lambda *args, **kwargs: diff)
    return responsibility,execution


def test_both_ci_callers_accept_behavior_additions_and_renames_without_path_exemptions(monkeypatch,tmp_path):
    diff='\n'.join('A\ttests/sentinel/'+name for name in _PERMANENT_FEATURE_MODULES)
    diff+='\nR100\ttests/sentinel/test_old.py\ttests/sentinel/test_issuer_new_owner.py'
    diff+='\nM\ttests/sentinel/test_issue209_existing.py\n'
    responsibility,execution=_incident_ci_diff(monkeypatch,tmp_path,diff)
    assert responsibility._changed_incident_destinations('a'*40,[ROOT/'tests'])==[]
    assert execution._require_incident_anti_regrowth()=='a'*40


@pytest.mark.parametrize('change', ('A\ttests/sentinel/test_issue_541_new.py',
    'R100\ttests/sentinel/test_existing.py\ttests/sentinel/test_pr541_regression.py',
    'A\ttests/other_owner/test_review_regressions.py'))
def test_both_ci_callers_keep_rejecting_incident_additions_and_renames(monkeypatch,tmp_path,change):
    responsibility,execution=_incident_ci_diff(monkeypatch,tmp_path,change+'\n')
    destination=change.split('\t')[-1]
    assert responsibility._changed_incident_destinations('a'*40,[ROOT/'tests'])==[destination]
    with pytest.raises(AssertionError,match='new incident-named regression files are forbidden'):
        execution._require_incident_anti_regrowth()


def test_broad_prefix_regrowth_is_detected_by_real_ci_callers(monkeypatch,tmp_path):
    from tools import validate_test_responsibility as responsibility
    from tools import verify_test_owner_execution as execution
    broad=lambda path:any(path.rsplit('/',1)[-1].startswith('test_'+prefix)
                          for prefix in ('pr','issue','review'))
    monkeypatch.setattr(responsibility,'incident_named',broad)
    monkeypatch.setattr(execution,'incident_named',broad)
    with pytest.raises(AssertionError):
        test_both_ci_callers_accept_behavior_additions_and_renames_without_path_exemptions(monkeypatch,tmp_path)


def test_removing_incident_rejection_is_detected_by_real_ci_callers(monkeypatch,tmp_path):
    from tools import validate_test_responsibility as responsibility
    from tools import verify_test_owner_execution as execution
    monkeypatch.setattr(responsibility,'incident_named',lambda _:False)
    monkeypatch.setattr(execution,'incident_named',lambda _:False)
    with pytest.raises(AssertionError):
        test_both_ci_callers_keep_rejecting_incident_additions_and_renames(
            monkeypatch,tmp_path,'A\ttests/sentinel/test_issue_541_new.py')


def selector(name: str) -> str:
    return f"tests/sentinel/test_contracts.py::{name}"


def test_alpaca_contract_selectors_must_be_unique_exact_logical_nodeids():
    with pytest.raises(AssertionError, match="duplicate Alpaca contract selector"):
        validate_contract_selectors({"one": selector("test_same"), "two": selector("test_same")})
    with pytest.raises(AssertionError, match="exact logical pytest node id"):
        validate_contract_selectors({"short": "test_same"})
    with pytest.raises(AssertionError, match="parameters or wildcards"):
        validate_contract_selectors({"wild": selector("test_*")})


def test_contract_resolution_rejects_missing_renamed_and_substring_only_matches():
    required = {"cash": selector("test_cash")}
    collected = [selector("test_cash_one"), selector("test_cash_two")]
    with pytest.raises(AssertionError, match="did not collect exactly"):
        resolve_contracts(required, collected)
    with pytest.raises(AssertionError, match="did not collect exactly"):
        resolve_contracts(required, [selector("test_cash_renamed")])
    with pytest.raises(AssertionError, match="did not collect exactly"):
        resolve_contracts(required, [])


def test_parameter_instances_have_an_independent_exact_inventory():
    required = {"cash": selector("test_cash")}
    physical = [selector("test_cash") + "[paper]", selector("test_cash") + "[live]"]
    assert canonical_nodeid(physical[0]) == selector("test_cash")
    assert resolve_contracts(required, physical) == {"cash": sorted(physical)}
    assert validate_contract_instances(required, {"cash": physical}) == {"cash": sorted(physical)}
    with pytest.raises(AssertionError, match="physical contract escapes"):
        validate_contract_instances(required, {"cash": [selector("test_other") + "[paper]"]})


def test_delegated_contracts_cannot_escape_their_declared_owner_surface():
    authority = deepcopy(load_authority())
    authority["alpaca"]["required_contracts"]["escaped-contract"] = (
        "tests/sentinel/test_automation_service.py::test_escaped_contract")
    with pytest.raises(AssertionError, match="escape delegated owner surface"):
        _delegated_required_contracts(authority, "sentinel.complete")


def test_junit_evidence_exposes_owned_modules_that_are_missing_or_skipped(tmp_path):
    this_module = ROOT / "tests/scripts/test_test_responsibility.py"
    other_module = ROOT / "tests/scripts/test_merge_junit.py"
    junit = tmp_path / "one.xml"
    junit.write_text(
        '<testsuite tests="2">'
        '<testcase classname="tests.scripts.test_test_responsibility" name="test_seen"/>'
        '<testcase classname="tests.scripts.test_merge_junit" name="test_skipped">'
        '<skipped message="disabled"/></testcase>'
        '</testsuite>', encoding="utf-8")
    executed, logical = junit_execution([junit], [this_module, other_module])
    assert "tests/scripts/test_test_responsibility.py" in executed
    assert "tests/scripts/test_merge_junit.py" not in executed
    assert "tests/scripts/test_test_responsibility.py::test_seen" in logical
    assert "tests/scripts/test_merge_junit.py::test_skipped" not in logical


def test_directory_owner_discovery_automatically_includes_a_new_test_module(tmp_path):
    from tools.test_responsibility_lib import owned_test_modules

    owned = tmp_path / "tests/host_python38"
    owned.mkdir(parents=True)
    first = owned / "test_existing.py"
    second = owned / "test_new_regression.py"
    first.write_text("pass\n", encoding="utf-8")
    second.write_text("pass\n", encoding="utf-8")
    authority = {"owners": {"host": {"paths": ["tests/host_python38"]}}}
    assert owned_test_modules(authority, "host", root=tmp_path) == [first, second]


def test_global_test_universe_contains_current_owned_tests():
    authority = load_authority()
    roots = {path.relative_to(ROOT).as_posix() for path in _declared_test_roots(authority)}
    assert roots == {"tests"}
    modules = {path.relative_to(ROOT).as_posix() for path in _global_test_modules(authority)}
    assert any(path.startswith("tests/sentinel/test_alpaca") for path in modules)
    assert not any(path.startswith("research/") for path in modules)


def test_ci_job_binding_is_scoped_to_the_declared_job():
    workflow = """jobs:
  owner:
    steps:
      - run: echo owner
  neighbor:
    steps:
      - run: python tools/verify_test_owner_execution.py --owner example
"""
    owner = _job_body(workflow, "owner")
    neighbor = _job_body(workflow, "neighbor")
    assert "verify_test_owner_execution.py" not in owner
    assert "verify_test_owner_execution.py" in neighbor


def test_owner_execution_rejects_shell_noops_failure_masking_and_continue_on_error():
    owner = {"execution": {"kind": "pytest-junit"}}
    owners = {"example": owner}
    marker = "python tools/verify_test_owner_execution.py --owner example"

    bad_jobs = [
        f"""  owner:
    steps:
      - run: |
          # {marker}
""",
        f"""  owner:
    steps:
      - if: false
        run: {marker}
""",
        f"""  owner:
    steps:
      - run: echo harmless # {marker}
""",
        f"""  owner:
    steps:
      - run: echo \"{marker}\"
""",
        f"""  owner:
    steps:
      - run: if false; then {marker}; fi
""",
        f"""  owner:
    steps:
      - run: {marker} || true
""",
        f"""  owner:
    steps:
      - continue-on-error: true
        run: {marker}
""",
    ]
    for job in bad_jobs:
        with pytest.raises(AssertionError, match="authority scope"):
            _require_execution_binding("example", owner, job, owners)

    active = f"""  owner:
    steps:
      - run: {marker}
"""
    assert _require_execution_binding("example", owner, active, owners) == owner["execution"]


def test_scope_binding_parses_actual_matrix_and_checkout_fields_not_decoys():
    workflow = "name: test\non:\n  pull_request:\n    branches: [main]\njobs:\n"
    matrix_value = (
        "${{ fromJSON(github.event_name == 'pull_request' && "
        "'[\"exact-head\",\"synthetic-merge\"]' || '[\"exact-head\"]') }}")
    checkout_value = (
        "${{ matrix.scope == 'exact-head' && "
        "(github.event.pull_request.head.sha || github.sha) || github.sha }}")
    scopes = {"exact-head", "synthetic-merge"}
    job = f"""  owner:
    strategy:
      matrix:
        scope: {matrix_value}
    steps:
      - uses: actions/checkout@pinned
        with:
          ref: {checkout_value}
"""
    result = _require_scope_binding("owner", scopes, job, workflow)
    assert result["scopes"] == ["exact-head", "synthetic-merge"]

    missing_matrix = job.replace(f"scope: {matrix_value}", f"scope: exact-head\n    env:\n      DECOY: \"scope: {matrix_value}\"")
    with pytest.raises(AssertionError, match="authorized scope policy"):
        _require_scope_binding("owner", scopes, missing_matrix, workflow)

    checkout_decoy = job.replace(
        f"ref: {checkout_value}",
        f"ref: main\n        name: \"ref: {checkout_value}\"",
    )
    with pytest.raises(AssertionError, match="exact PR-head/synthetic-merge checkout"):
        _require_scope_binding("owner", scopes, checkout_decoy, workflow)

    with pytest.raises(AssertionError, match="exact PR-head/synthetic-merge checkout"):
        _require_scope_binding(
            "owner", scopes,
            job.replace("      - uses:", "      - if: false\n        uses:"),
            workflow)
    with pytest.raises(AssertionError, match="does not run on pull requests"):
        _require_scope_binding("owner", scopes, job, "name: test\non:\n  workflow_dispatch:\njobs:\n")

    advisory_matrix = (
        "${{ fromJSON(github.event_name == 'pull_request' && "
        "'[\"synthetic-merge\"]' || '[\"exact-head\"]') }}")
    advisory = job.replace(matrix_value, advisory_matrix)
    advisory_result = _require_scope_binding(
        "advisory", {"synthetic-merge"}, advisory, workflow)
    assert advisory_result["policy"] == "advisory-synthetic-once"
    with pytest.raises(AssertionError, match="authorized scope policy"):
        _require_scope_binding("advisory", {"synthetic-merge"}, job, workflow)


def test_host_python_owner_is_statically_bound_to_exact_3815():
    owner = {"execution": {"kind": "unittest-discovery"}}
    owners = {"host-python38.compatibility": owner}
    good = """  owner:
    steps:
      - uses: actions/setup-python@pinned
        with:
          python-version: '3.8.15'
      - if: ${{ matrix.scope == 'exact-head' }}
        run: |
          python scripts/sentinel_host_python.py
          python tools/run_unittest_owner.py --owner host-python38.compatibility --output evidence.json
"""
    assert _require_execution_binding(
        "host-python38.compatibility", owner, good, owners) == owner["execution"]
    with pytest.raises(AssertionError, match="exactly 3.8.15"):
        _require_execution_binding(
            "host-python38.compatibility", owner,
            good.replace("python-version: '3.8.15'", "python-version: '3.12.13'"), owners)
    with pytest.raises(AssertionError, match="runtime preflight is not executable"):
        _require_execution_binding(
            "host-python38.compatibility", owner,
            good.replace(
                "      - if: ${{ matrix.scope == 'exact-head' }}\n        run: |\n",
                "      - run: |\n",
            ),
            owners,
        )


def test_current_test_authority_keeps_same_workflow_dependency_binding():
    result = _require_merge_authority()
    assert result["carrier_job"] == "certification-and-durability"
    assert result["temporal_binding"] == "all lanes bound to the same workflow run, attempt, source and images"
    assert len(result["parallel_certification"]["suite_lanes"]) == 23
    registry = json.loads((ROOT / "scripts/go-archive-format-v1.json").read_bytes())
    retired = registry["retired_api_key"].split("_", 1)[0].lower()
    assert not (ROOT / ".github/workflows" / (retired + "-daily-replay.yml")).exists()
    assert retired + ".daily-replay" not in load_authority()["owners"]


def test_merge_authority_rejects_commented_disabled_and_masked_current_owner_evidence():
    sentinel = _promotion_pr_view((ROOT / ".github/workflows/sentinel-safety.yml").read_text())
    marker = "python tools/verify_test_owner_execution.py --owner sentinel.complete"
    assert marker in sentinel
    header = ("      - name: Re-collect and verify every protected test owner\n"
              "        if: ${{ matrix.scope == 'exact-head' }}\n"
              "        run: |\n")
    assert header in sentinel
    for changed in (sentinel.replace(marker, "# " + marker, 1),
                    sentinel.replace(header, header.replace("${{ matrix.scope == 'exact-head' }}", "false"), 1),
                    sentinel.replace(marker, marker + " || true", 1)):
        with pytest.raises(AssertionError, match="protected owner authority"):
            _require_merge_authority(sentinel_text=changed)


def test_protected_contexts_require_unconditional_tree_equivalence_proof():
    sentinel = _promotion_pr_view((ROOT / ".github/workflows/sentinel-safety.yml").read_text())
    marker = "python tools/verify_ci_scope.py"
    assert sentinel.count(marker) == 3
    missing = sentinel.replace(marker, "python tools/missing_scope_proof.py", 1)
    with pytest.raises(AssertionError, match="unconditional CI scope proof"):
        _require_merge_authority(sentinel_text=missing)

    disabled = sentinel.replace(
        "      - name: Prove exact execution or synthetic-tree equivalence\n",
        "      - name: Prove exact execution or synthetic-tree equivalence\n"
        "        if: false\n",
        1,
    )
    with pytest.raises(AssertionError, match="unconditional CI scope proof"):
        _require_merge_authority(sentinel_text=disabled)


@pytest.mark.parametrize("before,after", [
    ("needs: [runtime-build, parallel-certification]",
     "needs: [runtime-build]"),
    ("    if: always()\n", "    if: success()\n"),
    ("sentinel-rolling-2, sentinel-rolling-3", "sentinel-rolling-2"),
    ("sentinel-rolling-3, sentinel-rolling-4", "sentinel-rolling-3"),
    ("sentinel-general-4, sentinel-general-5", "sentinel-general-4"),
    ("sentinel-general-6, sentinel-general-7", "sentinel-general-6"),
    ("sentinel-current-workflow, sentinel-current-process-recovery", "sentinel-current-workflow"),
    ('python tools/sentinel_ci_shards.py --lane "$CI_LANE"',
     'python tools/sentinel_ci_shards.py --lane sentinel-general-0'),
    ("    name: sentinel-suite-${{ matrix.lane }}\n",
     "    name: sentinel-suite-${{ matrix.lane }}\n    if: false\n"),
    ("    name: sentinel-suite-${{ matrix.lane }}\n",
     "    name: sentinel-suite-${{ matrix.lane }}\n    continue-on-error: true\n"),
    ("      - name: Seal the successful lane evidence against the exact loaded images\n",
     "      - name: Seal the successful lane evidence against the exact loaded images\n        if: always()\n"),
    ("python tools/sentinel_ci_parallel_evidence.py assemble",
     "python tools/sentinel_ci_parallel_evidence.py assemble || true"),
    ("python tools/sentinel_ci_parallel_evidence.py verify-needs",
     "# python tools/sentinel_ci_parallel_evidence.py verify-needs"),
    ("CI_NEEDS: ${{ toJSON(needs) }}", "CI_NEEDS: '{}'"),
    ("        if: ${{ matrix.lane == 'sentinel-warmup' }}", "        if: false"),
    ("--fail-under=100.00", "--fail-under=0.00"),
    ("set -euo pipefail", "set -eu"),
    ("sentinel-runtime-build\n", "sentinel-runtime-build\n    if: false\n"),
    ("          name: sentinel-ci-bundle-${{ github.event.pull_request.head.sha || github.sha }}-${{ github.run_attempt }}",
     "          name: sentinel-ci-bundle-${{ github.event.pull_request.head.sha || github.sha }}-1"),
    ("          path: /tmp/sentinel-ci-bundle\n",
     "          path: /tmp/sentinel-ci-bundle\n          run-id: 12345\n"),
    ("ref: ${{ github.event.pull_request.head.sha || github.sha }}", "ref: main"),
])
def test_parallel_authority_rejects_weakened_dependencies_workers_or_evidence(before, after):
    sentinel = _promotion_pr_view((ROOT / ".github/workflows/sentinel-safety.yml").read_text())
    assert before in sentinel
    with pytest.raises(AssertionError, match="parallel certification"):
        _require_merge_authority(sentinel_text=sentinel.replace(before, after))


def test_protected_context_names_are_unique_in_template_and_concrete_forms():
    sentinel_path = ".github/workflows/sentinel-safety.yml"
    sentinel = _promotion_pr_view((ROOT / sentinel_path).read_text())
    assert _require_protected_context_uniqueness({sentinel_path: sentinel})

    for concrete in ("sentinel-exact-head", "sentinel-synthetic-merge",
                     "host-python-38-exact-head", "host-python-38-synthetic-merge"):
        spoof = f"""name: spoof
on:
  pull_request:
jobs:
  spoof:
    name: {concrete}
    steps:
      - run: true
"""
        with pytest.raises(AssertionError, match="must have exactly one workflow/job owner"):
            _require_protected_context_uniqueness({
                sentinel_path: sentinel,
                ".github/workflows/spoof.yml": spoof,
            })

    commented = """name: harmless
on:
  pull_request:
jobs:
  harmless:
    # name: sentinel-exact-head
    name: harmless
    steps:
      - run: true
"""
    assert _require_protected_context_uniqueness({
        sentinel_path: sentinel,
        ".github/workflows/harmless.yml": commented,
    })


def test_alpaca_pr_filter_covers_material_collection_and_runtime_inputs():
    workflow = (ROOT / ".github/workflows/alpaca-simulation-harness.yml").read_text()
    assert _require_alpaca_trigger_authority(workflow)["complete"] is True
    mutated = workflow.replace("      - 'pytest.ini'\n", "", 1)
    with pytest.raises(AssertionError, match="omits execution inputs"):
        _require_alpaca_trigger_authority(mutated)


def test_all_nine_alpaca_mutations_are_unconditionally_in_the_manifest_inventory():
    authority = load_authority()
    required = authority["alpaca"]["required_mutations"]
    assert [mutant.name for mutant in MUTANTS] == required
    assert len(MUTANTS) == 9


def test_authority_verifiers_do_not_depend_on_optimization_stripped_asserts():
    paths = [
        ROOT / "tools/validate_test_responsibility.py",
        ROOT / "tools/verify_ci_scope.py",
        ROOT / "tools/verify_internal_state_evidence.py",
    ]
    for path in paths:
        tree = ast.parse(path.read_text())
        assert not any(isinstance(node, ast.Assert) for node in ast.walk(tree)), path


def test_live_test_responsibility_authority_is_valid():
    result = validate_responsibility()
    assert result["verdict"] == "PASS"
    assert result["unowned_tests"] == []
    assert result["test_roots"] == ["tests"]
    assert set(result["scope_bindings"]) == set(result["ci_jobs"])
    assert result["alpaca_contract_instances"] > result["alpaca_contracts"]
    merge = result["merge_authority"]
    assert merge["carrier_job"] == "certification-and-durability"
    assert merge["alpaca_trigger"]["complete"] is True
    assert merge["protected_context_owners"]["sentinel-exact-head"] == {
        "workflow": ".github/workflows/sentinel-safety.yml",
        "job": "certification-and-durability",
    }
