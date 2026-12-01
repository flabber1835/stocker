from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
import yaml

from tools import sentinel_ci_parallel_evidence as evidence
from tools import sentinel_ci_shards as shards


@pytest.mark.parametrize("failed_lane", [None, "sentinel-general-0", "sentinel-general-4",
                                          "sentinel-general-5", "sentinel-general-6", "sentinel-general-7", "sentinel-current-workflow",
                                          "sentinel-current-process-recovery", "sentinel-rolling-2",
                                          "sentinel-rolling-4",
                                          "sentinel-contention", "sentinel-status",
                                          "sentinel-automation", "sentinel-warmup"])
def test_all_sentinel_workers_cover_each_module_once_and_propagate_failure(tmp_path, failed_lane):
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/sentinel-safety.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["parallel-certification"]["steps"]
    modules = {p.name for p in (root / "tests/sentinel").glob("test_*.py")}
    future_automation = "test_future_automation.py"
    automation = shards.AUTOMATION | {future_automation}
    modules |= {"test_future_ordinary.py", "test_rolling_future.py", future_automation}
    tests = tmp_path / "tests/sentinel"
    tests.mkdir(parents=True)
    for name in modules:
        (tests / name).touch()
    tools = tmp_path / "tools"
    tools.mkdir()
    selector = (root / "tools/sentinel_ci_shards.py").read_text(encoding="utf-8")
    selector = selector.replace("SPECIAL = AUTOMATION |",
        f"AUTOMATION = AUTOMATION | frozenset({{{future_automation!r}}})\nSPECIAL = AUTOMATION |", 1)
    (tools / "sentinel_ci_shards.py").write_text(selector, encoding="utf-8")
    shutil.copyfile(root / "tools/sentinel_ci_durations.json", tools / "sentinel_ci_durations.json")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "tests/sentinel"], cwd=tmp_path, check=True)
    output = tmp_path / "evidence"
    output.mkdir()
    binaries = tmp_path / "bin"
    binaries.mkdir()
    docker = binaries / "docker"
    docker.write_text(f"#!{sys.executable}\n" + '''import os, sys
from pathlib import Path
import xml.etree.ElementTree as ET
args = sys.argv[1:]
if os.environ.get('FAILED_LANE') == os.environ['CI_LANE']:
    raise SystemExit(7)
if 'report' in args and 'coverage' in args:
    raise SystemExit(0)
selected = [Path(a) for a in args if a.startswith('tests/sentinel/test_')]
suite = ET.Element('testsuite')
for p in selected:
    ET.SubElement(suite, 'testcase', classname=p.stem, name='owned_case')
target = next(a.split('=', 1)[1] for a in args if a.startswith('--junitxml='))
ET.ElementTree(suite).write(target)
''', encoding="utf-8")
    docker.chmod(0o755)
    lanes = evidence.SENTINEL_LANES
    for lane in lanes:
        condition = ("${{ startsWith(matrix.lane, 'sentinel-general-') }}"
                     if lane.startswith("sentinel-general-") else
                     "${{ startsWith(matrix.lane, 'sentinel-rolling-') }}"
                     if lane.startswith("sentinel-rolling-") else
                     "${{ startsWith(matrix.lane, 'sentinel-current-') }}"
                     if lane.startswith("sentinel-current-") else
                     "${{ matrix.lane == '" + lane + "' }}")
        step = next(s for s in steps if s.get("if") == condition)
        command = step["run"].replace("/evidence/", str(output) + "/")
        command = command.replace("/tmp/sentinel-lane-evidence", str(output))
        result = subprocess.run(["bash", "-c", command], cwd=tmp_path,
            capture_output=True, text=True, env={**os.environ,
                "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
                "CI_LANE": lane, "FAILED_LANE": failed_lane or ""})
        assert result.returncode == (7 if lane == failed_lane else 0), result.stdout + result.stderr
    cases = [case for lane in lanes if lane != failed_lane
             for case in ET.parse(output / f"{lane}.xml").iter("testcase")]
    expected = set(modules)
    if failed_lane:
        expected -= set(Path(path).name for path in
                        shards.plan([f"tests/sentinel/{name}" for name in modules
                                     if name != future_automation]).get(failed_lane, ()))
        if failed_lane in shards.CURRENT_LANES:
            expected.remove(Path(shards.CURRENT_LANES[failed_lane]).name)
        if failed_lane == "sentinel-contention":
            expected.remove("test_runtime_contention.py")
        if failed_lane == "sentinel-status":
            expected.remove("test_status_memory.py")
        if failed_lane == "sentinel-automation":
            expected -= automation
        if failed_lane == "sentinel-warmup":
            expected.remove("test_source_seed_warmup.py")
    assert {case.get("classname") + ".py" for case in cases} == expected
    assert len(cases) == len(expected)
    if failed_lane is None:
        assert evidence.merge([output / f"{lane}.xml" for lane in lanes],
                              output / "sentinel-complete.xml") == len(modules)


def test_verifier_cgroup_gate_requires_the_installed_limit_and_propagates_failure(tmp_path):
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] /
        '.github/workflows/sentinel-safety.yml').read_text(encoding='utf-8'))
    step, = [s for s in workflow['jobs']['parallel-certification']['steps']
             if 'SENTINEL_QUALIFY_VERIFIER_CGROUP=1' in s.get('run', '')]
    assert step['if'] == "${{ matrix.lane == 'sentinel-status' }}"
    fake = tmp_path / 'docker'
    fake.write_text(f'#!{sys.executable}\n' + """
import sys
args = sys.argv[1:]
assert {'--network','none','--cpus=1','--memory=1g','--memory-swap=1g',
        'SENTINEL_QUALIFY_VERIFIER_CGROUP=1','--junitxml=/evidence/verifier-cgroup.xml',
        'tests/sentinel/test_verifier_queue_wakeup.py::test_financial_children_share_working_memory_and_retire_before_owner_release'} <= set(args)
raise SystemExit(7)
""")
    fake.chmod(0o755)
    command = step['run'].replace('/tmp/sentinel-lane-evidence', str(tmp_path))
    env = {**os.environ, 'PATH': str(tmp_path) + os.pathsep + os.environ['PATH']}
    assert subprocess.run(['bash', '-c', command], env=env).returncode == 7
    assert 'verifier-cgroup.xml' in evidence.REQUIRED_FILES['sentinel-status']


def test_minimum_host_lane_reserves_checkout_margin_without_weakening_evidence():
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] /
                              '.github/workflows/sentinel-safety.yml').read_text(encoding='utf-8'))
    job = workflow['jobs']['host-python-38-compatibility']
    budget = job['timeout-minutes']
    assert type(budget) is int
    # The former ten-minute job was exhausted inside checkout. Keep its
    # execution/evidence allowance after a bounded fifteen-minute setup margin.
    assert 15 + 10 <= budget <= 30
    assert job['strategy']['fail-fast'] is False
    assert 'exact-head' in job['strategy']['matrix']['scope']
    assert 'synthetic-merge' in job['strategy']['matrix']['scope']
    proof = next(step for step in job['steps']
                 if step.get('name') == 'Prove exact execution or synthetic-tree equivalence')
    assert 'python tools/verify_ci_scope.py' in proof['run']
    retained = next(step for step in job['steps']
                    if step.get('name') == 'Retain host Python 3.8 execution evidence')
    assert retained['if'] == 'always()'
    assert retained['with']['if-no-files-found'] == 'error'


def test_workflow_declares_every_reviewed_worker_once():
    workflow=yaml.safe_load((Path(__file__).resolve().parents[2] /
                            '.github/workflows/sentinel-safety.yml').read_text(encoding='utf-8'))
    lanes=workflow['jobs']['parallel-certification']['strategy']['matrix']['lane']
    assert len(lanes)==len(set(lanes))==23
    assert set(lanes)==set(evidence.LANES)
    assert len(evidence.GENERAL_LANES)==8 and len(evidence.ROLLING_LANES)==5
    assert set(shards.CURRENT_LANES).issubset(lanes)


def _assert_release_seal_precedes_bundle(steps):
    gate = next(i for i, step in enumerate(steps)
                if step.get('name') == 'Verify complete release source seal before parallel qualification')
    export = next(i for i, step in enumerate(steps)
                  if step.get('name') == 'Export checksummed exact runtime and test-lens bundle')
    assert gate < export
    step = steps[gate]
    assert step['if'] == steps[export]['if'] == "${{ needs.qualification-source.outputs.mode == 'full' }}"
    assert not step.get('continue-on-error', False)
    assert step['run'].strip() == (
        'docker run --rm --network none sentinel-test:ci \\\n'
        '  tests/sentinel/test_transition_registry.py::test_current_full_refactor_seal_preserves_exact_baseline_and_refuses_unknown_bytes \\\n'
        '  -q --tb=short')


def _release_steps():
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] /
                              '.github/workflows/sentinel-safety.yml').read_text(encoding='utf-8'))
    return workflow['jobs']['runtime-build']['steps']


def test_unsealed_release_is_checked_before_exporting_to_parallel_workers():
    _assert_release_seal_precedes_bundle(_release_steps())


@pytest.mark.parametrize('defect', ['missing', 'after-export', 'ignored-failure', 'masked-exit'])
def test_bypassing_early_complete_source_gate_is_detected(defect):
    steps = _release_steps()
    gate = next(step for step in steps
                if step.get('name') == 'Verify complete release source seal before parallel qualification')
    if defect == 'missing':
        steps.remove(gate)
    elif defect == 'after-export':
        steps.remove(gate)
        steps.append(gate)
    elif defect == 'ignored-failure':
        gate['continue-on-error'] = True
    else:
        gate['run'] += ' || true'
    with pytest.raises((AssertionError, StopIteration)):
        _assert_release_seal_precedes_bundle(steps)


CERTIFIED_IMAGE_JOBS = (
    ("sentinel-safety.yml", "qualification-source"),
    ("sentinel-safety.yml", "host-python-38-compatibility"),
    ("sentinel-safety.yml", "runtime-build"),
    ("sentinel-safety.yml", "parallel-certification"),
    ("sentinel-safety.yml", "certification-and-durability"),
    ("sentinel-publish.yml", "publish-tested-main-image"),
)


def _certified_image_workflows():
    directory = Path(__file__).resolve().parents[2] / ".github/workflows"
    return {name: yaml.safe_load((directory / name).read_text(encoding="utf-8"))
            for name in {workflow for workflow, _ in CERTIFIED_IMAGE_JOBS}}


def _assert_one_certified_image_runner_generation(workflows):
    for name in workflows:
        expected = {job for workflow, job in CERTIFIED_IMAGE_JOBS if workflow == name}
        assert set(workflows[name]["jobs"]) == expected
    assert all(workflows[workflow]["jobs"][job]["runs-on"] == "ubuntu-24.04"
               for workflow, job in CERTIFIED_IMAGE_JOBS)


def test_certified_image_producers_consumers_and_publisher_pin_runner_generation():
    _assert_one_certified_image_runner_generation(_certified_image_workflows())


@pytest.mark.parametrize("workflow,job", CERTIFIED_IMAGE_JOBS)
def test_floating_one_certified_image_runner_is_detected(workflow, job):
    workflows = _certified_image_workflows()
    workflows[workflow]["jobs"][job]["runs-on"] = "ubuntu-latest"
    with pytest.raises(AssertionError):
        _assert_one_certified_image_runner_generation(workflows)


@pytest.mark.parametrize("lane", ["sentinel-general-6", "sentinel-general-7", "sentinel-rolling-4"])
def test_omitting_a_new_worker_is_detected(monkeypatch, lane):
    workflow=yaml.safe_load((Path(__file__).resolve().parents[2] /
                            '.github/workflows/sentinel-safety.yml').read_text(encoding='utf-8'))
    workflow['jobs']['parallel-certification']['strategy']['matrix']['lane'].remove(lane)
    monkeypatch.setattr(yaml,'safe_load',lambda _:workflow)
    with pytest.raises(AssertionError):
        test_workflow_declares_every_reviewed_worker_once()


def _repository_checkout_jobs():
    directory = Path(__file__).resolve().parents[2] / '.github/workflows'
    return [
        (path.name, name)
        for path in sorted(directory.glob('*.y*ml'))
        for name, job in yaml.safe_load(path.read_text(encoding='utf-8'))['jobs'].items()
        if any(step.get('uses', '').startswith('actions/checkout@')
               for step in job.get('steps', ()))
    ]


def _assert_overnight_budget(workflow):
    job = workflow['jobs']['endurance']
    checkout, build, observation, evidence = job['steps']
    assert checkout['uses'].startswith('actions/checkout@') and 'docker build' in build['run']
    assert '--duration-seconds 14400 ' in observation['run']
    assert evidence['uses'].startswith('actions/upload-artifact@') and evidence['if'] == 'always()'
    step_limits = [step['timeout-minutes'] for step in job['steps']]
    # Keep checkout, image building and failure artifacts outside the continuous
    # four-hour campaign, with ten minutes for initializing/stopping its workers.
    assert step_limits == [20, 25, 250, 5]
    assert job['timeout-minutes'] == sum(step_limits) == 300
    assert workflow['concurrency'] == {'group': 'idle-open-endurance', 'cancel-in-progress': False}


@pytest.mark.parametrize('workflow_name,job_name', _repository_checkout_jobs())
def test_checkout_jobs_reserve_setup_time_and_retain_bounded_deadlines(workflow_name, job_name):
    path = Path(__file__).resolve().parents[2] / '.github/workflows' / workflow_name
    workflow = yaml.safe_load(path.read_text(encoding='utf-8'))
    job = workflow['jobs'][job_name]
    budget = job.get('timeout-minutes')
    if (workflow_name, job_name) == ('idle-open-endurance.yml', 'endurance'):
        _assert_overnight_budget(workflow)
    elif type(budget) is int:
        # Checkout exhausted both ten- and fifteen-minute CI jobs before tests.
        # Short jobs reserve setup time; existing long campaigns stay bounded.
        assert 30 <= budget <= 60, (workflow_name, job_name, budget)
    else:
        assert budget in {
            "${{ matrix.lane == 'sentinel-warmup' && 90 || "
            "(startsWith(matrix.lane, 'sentinel-rolling-') || "
            "startsWith(matrix.lane, 'sentinel-general-') || "
            "startsWith(matrix.lane, 'sentinel-current-')) && 60 || 45 }}",
            "${{ github.event_name == 'workflow_dispatch' && 360 || 180 }}",
        }, (workflow_name, job_name, budget)


@pytest.mark.parametrize('fault', ['shorter-observation', 'checkout-starved', 'unbounded',
                                   'evidence-starved', 'interrupted'])
def test_overnight_budget_rejects_shortened_or_unbounded_campaign(fault):
    path = Path(__file__).resolve().parents[2] / '.github/workflows/idle-open-endurance.yml'
    workflow = yaml.safe_load(path.read_text(encoding='utf-8'))
    job = workflow['jobs']['endurance']
    if fault == 'shorter-observation':
        job['steps'][2]['run'] = job['steps'][2]['run'].replace('14400', '3600')
    elif fault == 'checkout-starved':
        job['steps'][0]['timeout-minutes'] = 5
    elif fault == 'unbounded':
        job['timeout-minutes'] = 360
    elif fault == 'evidence-starved':
        job['timeout-minutes'] = 295
    else:
        workflow['concurrency']['cancel-in-progress'] = True
    with pytest.raises(AssertionError):
        _assert_overnight_budget(workflow)


def test_large_lanes_have_bounded_setup_margin_and_stream_all_test_evidence():
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] /
                              ".github/workflows/sentinel-safety.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["parallel-certification"]
    assert job["timeout-minutes"] == (
        "${{ matrix.lane == 'sentinel-warmup' && 90 || "
        "(startsWith(matrix.lane, 'sentinel-rolling-') || "
        "startsWith(matrix.lane, 'sentinel-general-') || "
        "startsWith(matrix.lane, 'sentinel-current-')) && 60 || 45 }}"
    )
    step = next(step for step in job["steps"]
                if step.get("if") == "${{ matrix.lane == 'sentinel-warmup' }}")
    command = step["run"]
    assert "tests/sentinel/test_source_seed_warmup.py -vv -ra" in command
    assert "--capture=tee-sys --durations=10" in command
    assert "--junitxml=/evidence/sentinel-warmup.xml" in command
    assert "set -euo pipefail" in command
    assert "2>&1 | tee /tmp/sentinel-lane-evidence/summary.txt" in command


@pytest.mark.parametrize("budget", [None,
    "${{ (matrix.lane == 'sentinel-warmup' || "
    "startsWith(matrix.lane, 'sentinel-rolling-') || "
    "startsWith(matrix.lane, 'sentinel-general-')) && 60 || 45 }}",
])
def test_large_lane_budget_guard_rejects_missing_and_obsolete_warmup_allowance(monkeypatch, budget):
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] /
                              ".github/workflows/sentinel-safety.yml").read_text(encoding="utf-8"))
    workflow["jobs"]["parallel-certification"]["timeout-minutes"] = budget
    monkeypatch.setattr(yaml, "safe_load", lambda _: workflow)
    with pytest.raises(AssertionError):
        test_large_lanes_have_bounded_setup_margin_and_stream_all_test_evidence()


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    source = {"commit": "a" * 40, "tree": "b" * 40,
              "workflow_run": 123, "workflow_attempt": 1}
    images = {"sentinel:ci": "sha256:" + "c" * 64,
              "sentinel-test:ci": "sha256:" + "d" * 64}
    calls = []
    monkeypatch.setattr(evidence, "_source_identity", lambda root: deepcopy(source))
    monkeypatch.setattr(evidence, "_docker_image_identity",
                        lambda root, ref: (images[ref], "a" * 40))

    def docker(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "save":
            Path(argv[3]).write_bytes(" ".join(argv[4:]).encode())

    monkeypatch.setattr(evidence.subprocess, "run", docker)
    bundle = tmp_path / "bundle"
    evidence.build_bundle(tmp_path, bundle)
    workers = tmp_path / "workers"
    workers.mkdir()
    for lane in evidence.LANES:
        directory = workers / lane
        directory.mkdir()
        for name in evidence.REQUIRED_FILES[lane]:
            path = directory / name
            if name.endswith(".xml"):
                path.write_text('<testsuite><testcase classname="' + lane +
                                '" name="test_pass"/></testsuite>', encoding="utf-8")
            elif name == "summary.txt":
                path.write_text("1 passed\n", encoding="utf-8")
            else:
                path.write_text("{}\n", encoding="utf-8")
        evidence.complete_lane(tmp_path, bundle, directory, lane)
    needs = {key: {"result": "success"} for key in evidence.DEPENDENCIES}
    return tmp_path, bundle, workers, needs, source, images, calls


def test_loads_once_built_archives_and_reobserves_both_image_ids(campaign):
    root, bundle, _, _, _, _, calls = campaign
    result = evidence.verify_bundle(root, bundle, load=True)
    assert set(result["files"]) == {"images.tar"}
    assert [argv[1] for argv in calls] == ["save", "load"]
    assert calls[0][-2:] == ["sentinel:ci", "sentinel-test:ci"]


@pytest.mark.parametrize("field", ["commit", "tree", "workflow_run", "workflow_attempt"])
def test_bundle_refuses_stale_source_or_attempt_before_loading(campaign, field):
    root, bundle, _, _, source, _, calls = campaign
    source[field] = source[field] + 1 if isinstance(source[field], int) else "e" * 40
    with pytest.raises(ValueError, match=field):
        evidence.verify_bundle(root, bundle, load=True)
    assert len(calls) == 1


@pytest.mark.parametrize("reference", ["sentinel:ci", "sentinel-test:ci"])
def test_refuses_different_loaded_image_id(campaign, reference):
    root, bundle, _, _, _, images, _ = campaign
    images[reference] = "sha256:" + "e" * 64
    with pytest.raises(ValueError, match="image IDs differ") as caught:
        evidence.verify_bundle(root, bundle)
    assert reference in str(caught.value)
    assert images[reference] in str(caught.value)
    assert ("sha256:" + ("c" if reference == "sentinel:ci" else "d") * 64
            ) in str(caught.value)


@pytest.mark.parametrize("image_id", ["unexpected text", "sha256:" + "A" * 64, 7])
def test_unbounded_manifest_image_id_refuses_before_diagnostic(campaign, image_id):
    root, bundle, _, _, _, _, _ = campaign
    manifest = json.loads((bundle / "identity.json").read_text(encoding="utf-8"))
    manifest["images"]["sentinel:ci"] = image_id
    (bundle / "identity.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid runtime bundle image identity inventory"):
        evidence.verify_bundle(root, bundle)


def test_refuses_wrong_image_source_label(campaign, monkeypatch):
    root, bundle, _, _, _, images, _ = campaign
    monkeypatch.setattr(evidence, "_docker_image_identity",
                        lambda root, ref: (images[ref], "f" * 40))
    with pytest.raises(ValueError, match="revision differs"):
        evidence.verify_bundle(root, bundle)


@pytest.mark.parametrize("fault", ["changed", "missing", "extra"])
def test_bundle_checks_exact_archive_inventory_and_bytes(campaign, fault):
    root, bundle, _, _, _, _, calls = campaign
    if fault == "changed":
        (bundle / "images.tar").write_bytes(b"different image archive")
    elif fault == "missing":
        (bundle / "images.tar").unlink()
    else:
        (bundle / "unverified.tar").write_bytes(b"extra")
    with pytest.raises(ValueError, match="inventory/hash"):
        evidence.verify_bundle(root, bundle, load=True)
    assert len(calls) == 1


@pytest.mark.parametrize("dependency", sorted(evidence.DEPENDENCIES))
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", None])
def test_every_unsuccessful_dependency_refuses_certification(campaign, dependency, result):
    root, bundle, workers, needs, _, _, _ = campaign
    needs[dependency]["result"] = result
    with pytest.raises(ValueError, match="did not succeed"):
        evidence.assemble(root, bundle, workers, needs, root / "output")
    assert not (root / "output").exists()


@pytest.mark.parametrize("fault", ["missing", "extra"])
def test_exact_dependency_inventory_is_mandatory(campaign, fault):
    root, bundle, workers, needs, _, _, _ = campaign
    if fault == "missing":
        del needs["parallel-certification"]
    else:
        needs["unreviewed-job"] = {"result": "success"}
    with pytest.raises(ValueError, match="dependency inventory"):
        evidence.verify_lanes(root, bundle, workers, needs)


@pytest.mark.parametrize("lane", evidence.LANES)
def test_each_lane_is_required_even_when_github_needs_succeeded(campaign, lane):
    root, bundle, workers, needs, _, _, _ = campaign
    shutil.rmtree(workers / lane)
    with pytest.raises(ValueError, match="missing or extra"):
        evidence.verify_lanes(root, bundle, workers, needs)


@pytest.mark.parametrize("fault", ["duplicate", "undeclared", "stale-attempt", "attempt-bool", "wrong-image",
                                  "wrong-bundle", "missing-file", "changed-file", "extra-file"])
def test_receipts_refuse_mixed_or_incomplete_evidence(campaign, fault):
    root, bundle, workers, needs, _, _, _ = campaign
    directory = workers / "sentinel-warmup"
    receipt = json.loads((directory / "receipt.json").read_text())
    if fault == "duplicate":
        receipt["lane"] = "sentinel-general-0"
    elif fault == "undeclared":
        receipt["lane"] = "some-other-suite"
    elif fault == "stale-attempt":
        receipt["identity"]["workflow_attempt"] += 1
    elif fault == "attempt-bool":
        receipt["identity"]["workflow_attempt"] = True
    elif fault == "wrong-image":
        receipt["identity"]["images"]["sentinel-test:ci"] = "sha256:" + "e" * 64
    elif fault == "wrong-bundle":
        receipt["bundle_sha256"] = "f" * 64
    elif fault == "missing-file":
        (directory / "sentinel-warmup.xml").unlink()
    elif fault == "changed-file":
        (directory / "summary.txt").write_text("unverified result\n")
    else:
        (directory / "unverified.txt").write_text("extra\n")
    evidence._write_json(directory / "receipt.json", receipt)
    with pytest.raises(ValueError):
        evidence.verify_lanes(root, bundle, workers, needs)


def test_assembly_merges_all_sentinel_partitions_and_preserves_mutants(campaign):
    root, bundle, workers, needs, _, _, _ = campaign
    output = root / "output"
    result = evidence.assemble(root, bundle, workers, needs, output)
    assert result["sentinel_tests"] == len(evidence.MAIN_LANES) + 2
    assert result["lanes"] == list(evidence.LANES)
    assert f"{len(evidence.MAIN_LANES) + 2} passed (complete disjoint Sentinel JUnit union)" in (
        output / "sentinel-complete.txt").read_text()
    assert (output / "sentinel-mutation-evidence/report.json").read_bytes() == (
        workers / "mutations/report.json").read_bytes()


@pytest.mark.parametrize("fault", ["duplicate", "failure", "error", "skipped"])
def test_valid_receipt_cannot_hide_duplicate_or_nonpassing_sentinel_junit(campaign, fault):
    root, bundle, workers, needs, _, _, _ = campaign
    directory = workers / "sentinel-warmup"
    if fault == "duplicate":
        body = (workers / "sentinel-general-0/sentinel-general-0.xml").read_text()
    else:
        body = ('<testsuite><testcase classname="sentinel-warmup" name="test_pass">'
                f'<{fault}/></testcase></testsuite>')
    (directory / "sentinel-warmup.xml").write_text(body, encoding="utf-8")
    (directory / "receipt.json").unlink()
    evidence.complete_lane(root, bundle, directory, "sentinel-warmup")
    with pytest.raises(ValueError, match="duplicate|non-passing"):
        evidence.assemble(root, bundle, workers, needs, root / "output")


def test_shell_syntax_step_checks_each_tracked_script_and_fails_on_later_file(tmp_path):
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/sentinel-safety.yml").read_text())
    step = next(s for s in workflow["jobs"]["parallel-certification"]["steps"]
                if s.get("name") == "Validate shell and Compose surfaces")
    run = step["run"]
    syntax = run[:run.index('mkdir -p')]
    (tmp_path / "a-valid.sh").write_text("true\n")
    (tmp_path / "z-invalid.sh").write_text("if\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "a-valid.sh", "z-invalid.sh"], cwd=tmp_path, check=True)
    result = subprocess.run(["bash", "-c", syntax], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "z-invalid.sh" in result.stderr
    (tmp_path / "z-invalid.sh").write_text("true\n")
    assert subprocess.run(["bash", "-c", syntax], cwd=tmp_path, capture_output=True).returncode == 0
    (tmp_path / "z-invalid.sh").write_text("if\n")
    broken = syntax.replace('for script in "${shell_scripts[@]}"; do\n  bash -n "$script"\ndone',
                            'bash -n "${shell_scripts[@]}"')
    assert broken != syntax
    assert subprocess.run(["bash", "-c", broken], cwd=tmp_path, capture_output=True).returncode == 0


def test_test_lens_build_keeps_smoke_checks_and_runs_operator_owner_once():
    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / "Dockerfile.sentinel-test").read_text()
    assert "RUN python -m pytest tests/scripts" not in dockerfile
    assert "RUN python -m pytest tests/sentinel/test_image_layout.py" in dockerfile
    assert "tests/sentinel/test_panel_browser_refresh.py" in dockerfile
    workflow = (root / ".github/workflows/sentinel-safety.yml").read_text()
    assert "sentinel-test:ci tests/scripts -q -ra" in workflow
