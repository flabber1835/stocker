"""Local capacity evidence must reject incomplete work and resource pressure."""
import argparse
import ast
import inspect
import json

import pytest

from tools.acquisition_resources import fixtures, measurement, runner


def test_sampler_retains_phase_peaks_without_retaining_samples(tmp_path, monkeypatch):
    monitor = measurement.Measurement(tmp_path)
    monkeypatch.setattr(measurement, 'cgroup', lambda: {'final': True})
    monkeypatch.setattr(measurement, 'process_peak', lambda: 123)
    for index in range(10000):
        monitor._record(dict(phase='first' if index < 5000 else 'second',
            working=10000-index, anon=index, storage=dict(
                cache_bytes=index, partial_bytes=10000-index, other_bytes=1)))
    result = monitor.result()
    assert monitor.samples == result['samples'] == 10000
    assert len(monitor.phases) == 2
    assert result['phases']['first'] == dict(working_peak_bytes=10000, anon_peak_bytes=4999)
    assert result['phases']['second'] == dict(working_peak_bytes=5000, anon_peak_bytes=9999)
    assert result['working_peak_bytes'] == 10000
    assert result['sampled_disk_peaks'] == dict(cache_bytes=9999, partial_bytes=10000, other_bytes=1)


def healthy():
    return dict(cgroup=dict(limit=1000, events=dict(oom=0, oom_kill=0)),
                samples=10, working_peak_bytes=799)


def invalid(guard):
    value = healthy()
    if guard == 0:
        value["cgroup"]["limit"] = 2000
    elif guard == 1:
        value["samples"] = 0
    elif guard == 2:
        value["cgroup"]["events"]["oom"] = 1
    elif guard == 3:
        value["cgroup"]["events"]["oom_kill"] = 1
    elif guard == 4:
        value["working_peak_bytes"] = 800
    return value


def test_positive_control_and_memory_boundary():
    assert measurement.qualifies(healthy(), 1000)
    for peak in (0, -1, 800, 1000):
        value = healthy()
        value["working_peak_bytes"] = peak
        assert not measurement.qualifies(value, 1000)


@pytest.mark.parametrize("guard", range(5))
def test_pressure_or_missing_samples_refuses(guard):
    assert not measurement.qualifies(invalid(guard), 1000)


@pytest.mark.parametrize("key", ("oom", "oom_kill"))
def test_missing_kernel_events_cannot_pass(key):
    value = healthy()
    del value["cgroup"]["events"][key]
    with pytest.raises(KeyError):
        measurement.qualifies(value, 1000)


@pytest.mark.parametrize("guard", range(5))
def test_each_guard_has_a_killed_removal_mutant(guard):
    # Execute the actual predicate with exactly one conjunct removed. The same
    # negative input above must catch it, with a valid positive control retained.
    tree = ast.parse(inspect.getsource(measurement.qualifies))
    returned = tree.body[0].body[0].value
    assert isinstance(returned, ast.BoolOp) and len(returned.values) == 5
    returned.values[guard] = ast.Constant(value=True)
    namespace = {}
    exec(compile(ast.fix_missing_locations(tree), "<removed-resource-guard>", "exec"), namespace)
    mutant = namespace["qualifies"]
    assert mutant(healthy(), 1000)
    with pytest.raises(AssertionError):
        assert not mutant(invalid(guard), 1000)


def test_cgroup_working_set_excludes_inactive_file_cache(tmp_path):
    for name, value in {"memory.current": "900", "memory.peak": "950", "memory.max": "1000",
                        "memory.stat": "anon 300\ninactive_file 400\n",
                        "memory.events": "oom 0\noom_kill 0\n"}.items():
        (tmp_path / name).write_text(value)
    result = measurement.cgroup(tmp_path)
    assert result["working"] == 500 and result["anon"] == 300 and result["peak"] == 950
    (tmp_path / "memory.max").write_text("max\n")
    unbounded = measurement.cgroup(tmp_path)
    assert unbounded["limit"] is None and unbounded["working"] == result["working"]
    assert not measurement.qualifies({**healthy(), "cgroup": unbounded}, 1000)
    (tmp_path / "memory.peak").unlink()
    with pytest.raises(FileNotFoundError):
        measurement.cgroup(tmp_path)


@pytest.mark.parametrize("kernel_limit,expected", [("max", None), ("1000", 1000)])
def test_database_sampler_uses_the_kernel_ceiling(monkeypatch, kernel_limit, expected):
    stats = ("oom 0\noom_kill 0\nfile 100\ninactive_file 100\nactive_file 0\n"
             "anon 400\nshmem 0\nslab_unreclaimable 0\nkernel_stack 0\npagetables 0")
    monkeypatch.setattr(runner, "command", lambda *args: f"500\n600\n{kernel_limit}\n{stats}")
    result = runner.database_memory("database")
    assert result["limit"] == expected
    assert measurement.qualifies({**healthy(), "cgroup": result}, 1000) == (expected == 1000)


def test_native_resource_profile_reuses_retained_price_pages(tmp_path, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer
    from tests.support.postgres import _EphemeralPostgres
    from tools.acquisition_resources import worker
    profile = fixtures.Profile(name="test", securities=2, tickers=3, actions=7, formation=False)
    server = ThreadingHTTPServer(('127.0.0.1', 0), fixtures.handler(profile))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    db = _EphemeralPostgres()
    db.start()
    thread.start()
    try:
        monkeypatch.setenv('RESOURCE_DSN', db.sync_dsn)
        monkeypatch.setenv('SENTINEL_STATE_DIR', str(tmp_path))
        monkeypatch.setenv('ALPACA_API_KEY', 'fixture-data-id')
        monkeypatch.setenv('ALPACA_SECRET_KEY', 'fixture-data-secret')
        monkeypatch.setenv('OPENFIGI_API_KEY', 'fixture-mapping')
        from sentinel import backup_runtime_authority
        monkeypatch.setattr(backup_runtime_authority, 'POLICY_MARKER', tmp_path/'no-policy')
        result = worker.run(profile, 2, address=f'http://127.0.0.1:{server.server_port}')
        cold, replay = result['cycles']
        assert cold['rows'] == replay['rows'] == 600
        assert cold['provider']['/v2/stocks/bars'] == replay['provider']['/v2/stocks/bars'] > 0
        assert cold['provider']['/v3/mapping'] == replay['provider']['/v3/mapping'] > 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        db.stop()


@pytest.mark.parametrize("failure", (RuntimeError, KeyboardInterrupt))
def test_primary_failure_is_retained_even_when_cleanup_fails(tmp_path, monkeypatch, failure):
    def command(*args, **kwargs):
        if args[1:3] == ("image", "inspect"):
            return '[{"Id":"synthetic-image"}]'
        if args[1:3] == ("network", "create"):
            return "created"
        if args[1:3] == ("volume", "create"):
            raise failure("primary creation failure")
        if args[1] == "inspect":
            return "[]"
        raise RuntimeError("cleanup failure")
    monkeypatch.setattr(runner, "command", command)
    output = tmp_path / "report.json"
    args = argparse.Namespace(profile="smoke", worker_memory_mib=4096,
                              worker_cpus=2, deadline_seconds=60, image="fixture", output=output, cycles=2)
    assert runner.run(args)
    result = json.loads(output.read_text())
    assert result["verdict"] == "FAIL"
    assert "primary creation failure" in result["failure"]
    assert "cleanup failure" in result["cleanup_errors"][0]


def _fake_resource_experiment(tmp_path, monkeypatch, *, fail_at=None, after_creation=True,
                              failure=RuntimeError, cleanup_failure=False):
    """Exercise the actual runner; no Docker, provider or database is started."""
    from types import SimpleNamespace
    import hashlib
    args = argparse.Namespace(profile="smoke", worker_memory_mib=4096,
        worker_cpus=2, deadline_seconds=60, image="fixture", output=tmp_path / "report.json", cycles=2)
    events, owned, removed = [], set(), []
    objects = {}
    volume_number = 0
    limit = args.worker_memory_mib * 1024**2

    def command(*argv, **kwargs):
        nonlocal volume_number
        events.append(tuple(argv))
        if argv[1:3] == ("image", "inspect"):
            if fail_at == "image":
                raise failure("primary failure")
            return json.dumps([dict(Id="postgres-image" if argv[-1] == runner.POSTGRES else "synthetic-image")])
        if argv[1:3] == ("network", "create"):
            stage, name, kind = "network", argv[-1], "network"
        elif argv[1:3] == ("volume", "create"):
            volume_number += 1
            stage, name, kind = f"volume-{volume_number}", argv[-1], "volume"
        elif argv[1] == "run":
            name = argv[argv.index("--name") + 1]
            stage = "database" if name.endswith("-db") else name.rsplit("-", 1)[-1]
            kind = "container"
        else:
            stage = name = None
        if stage is not None:
            if fail_at == stage and not after_creation:
                raise failure("primary failure")
            identity = hashlib.sha256((kind + name).encode()).hexdigest()
            labels = dict([argv[argv.index("--label") + 1].split("=", 1)])
            value = dict(Name="/" + name if kind == "container" else name, Id=identity,
                         CreatedAt="2026-12-03T00:00:00Z", Labels=labels)
            if kind == "container":
                budget = runner.GIB if name.endswith("-db") else limit
                cpus = 1.5 if name.endswith("-db") else args.worker_cpus
                value.update(Config=dict(Labels=labels),
                    Image="postgres-image" if stage == "database" else "synthetic-image",
                    State=dict(Running=False, ExitCode=0, OOMKilled=False),
                    HostConfig=dict(Memory=budget, MemorySwap=budget,
                                    NanoCpus=int(cpus * 10**9), ShmSize=runner.GIB))
            objects[kind, name] = value
            owned.add((kind, name))
            if fail_at == stage:
                raise failure("primary failure")
            return name if kind == "volume" else identity
        if argv[1] == "inspect" or argv[1:3] in (("volume", "inspect"), ("network", "inspect")):
            name = argv[-1]
            kind = "container" if argv[1] == "inspect" else argv[1]
            if fail_at == "inspect" and name.endswith("-worker"):
                raise failure("primary inspection failure")
            if (kind, name) not in owned:
                return "[]"
            return json.dumps([objects[kind, name]])
        if argv[1] == "logs":
            if fail_at == "measurement":
                raise failure("primary measurement failure")
            value = healthy()
            value["cgroup"]["limit"] = limit
            return json.dumps(dict(event="result", measurement=value))
        if argv[1] == "rm" or argv[1:3] in (("volume", "rm"), ("network", "rm")):
            kind = "container" if argv[1] == "rm" else argv[1]
            target = argv[-1]
            names = [name for (object_kind, name), value in objects.items()
                     if object_kind == kind and (value["Id"] == target or name == target)]
            assert len(names) == 1, "cleanup targeted an unowned identity"
            name = names[0]
            removed.append((kind, name))
            if cleanup_failure and name.endswith("-worker"):
                raise OSError("secondary cleanup failure")
            owned.discard((kind, name))
            return "removed"
        raise AssertionError(f"unexpected Docker request: {argv}")

    def observe():
        events.append(("observe",))
        return dict(linux_available_bytes=16 * runner.GIB, windows=None)

    monkeypatch.setattr(runner, "command", command)
    monkeypatch.setattr(runner, "ready", lambda *a: None)
    monkeypatch.setattr(runner, "database_memory", lambda *_: dict(
        limit=runner.GIB, working=10, anon=10, events=dict(oom=0, oom_kill=0)))
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="retained logs", stderr=""))
    monkeypatch.setattr(runner.memory, "observe", observe)
    return args, events, owned, removed


@pytest.mark.parametrize("stage", ["image", "network", "volume-1", "volume-2",
                                  "database", "provider", "worker", "measurement"])
@pytest.mark.parametrize("after_creation", [False, True])
def test_each_creation_failure_cleans_only_its_requested_resources(tmp_path, monkeypatch, stage, after_creation):
    args, events, owned, removed = _fake_resource_experiment(
        tmp_path, monkeypatch, fail_at=stage, after_creation=after_creation)
    assert runner.run(args)
    assert not owned, "a failed resource request escaped cleanup"
    result = json.loads(args.output.read_text())
    assert result["verdict"] == "FAIL" and "primary" in result["failure"]
    requested = [(argv[1], argv[-1]) for argv in events if argv[1:3] in
                 (("network", "create"), ("volume", "create"))]
    requested += [("container", argv[argv.index("--name") + 1]) for argv in events if argv[1:2] == ("run",)]
    assert set(removed) <= set(requested), "cleanup reached an unrequested resource"


def _exercise_report_write_failure(tmp_path, monkeypatch, *, error, always=False, primary=False,
                                    cleanup_failure=False):
    args, events, owned, removed = _fake_resource_experiment(tmp_path, monkeypatch,
        fail_at="measurement" if primary else None, cleanup_failure=cleanup_failure)
    original_write = runner.atomic_json
    writes = []

    def write(path, *a, **k):
        if path == args.output:
            writes.append(path)
            if always or len(writes) == 1:
                raise error("report storage unavailable")
        return original_write(path, *a, **k)

    monkeypatch.setattr(runner, "atomic_json", write)
    escaped = None
    try:
        result = runner.run(args)
    except (Exception, KeyboardInterrupt) as exc:
        escaped = exc
    assert escaped is None, "report error escaped before unconditional cleanup"
    assert result and len(removed) == 6, "report storage prevented cleanup attempts"
    assert len(owned) == (1 if cleanup_failure else 0)
    return args, writes


@pytest.mark.parametrize("error", [PermissionError, OSError, KeyboardInterrupt])
def test_report_write_failure_cannot_skip_cleanup_or_return_pass(tmp_path, monkeypatch, error):
    args, writes = _exercise_report_write_failure(tmp_path, monkeypatch, error=error)
    report = json.loads(args.output.read_text())
    assert len(writes) == 2 and report["verdict"] == "FAIL"
    assert report["report_errors"] == [f"{error.__name__}: report storage unavailable"]


def test_simultaneous_primary_report_and_cleanup_failures_retain_full_stderr_report(tmp_path, monkeypatch, capsys):
    import errno

    def disk_full(message):
        return OSError(errno.ENOSPC, message)

    args, writes = _exercise_report_write_failure(tmp_path, monkeypatch, error=disk_full,
        always=True, primary=True, cleanup_failure=True)
    report = json.loads(capsys.readouterr().err)["report"]
    assert not args.output.exists() and len(writes) == 2
    assert report["failure"] == "RuntimeError: primary measurement failure"
    assert len(report["report_errors"]) == 2
    assert all(f"[Errno {errno.ENOSPC}]" in message for message in report["report_errors"])
    assert any("secondary cleanup failure" in message for message in report["cleanup_errors"])


@pytest.mark.parametrize("stage", ["database", "provider", "worker", "measurement"])
def test_interrupted_experiment_still_cleans_owned_resources(tmp_path, monkeypatch, stage):
    args, _, owned, _ = _fake_resource_experiment(tmp_path, monkeypatch,
        fail_at=stage, failure=KeyboardInterrupt)
    assert runner.run(args) and not owned
    assert json.loads(args.output.read_text())["failure"].startswith("KeyboardInterrupt:")


def test_cleanup_inspection_failure_refuses_only_unverified_container_removal(tmp_path, monkeypatch):
    args, _, owned, removed = _fake_resource_experiment(tmp_path, monkeypatch)
    original = runner.command

    def command(*argv, **kwargs):
        if argv[1:2] == ("inspect",):
            # The measurement has already completed when final evidence is read.
            name = argv[-1]
            if name.endswith("-provider"):
                raise PermissionError("inspection unavailable")
        return original(*argv, **kwargs)

    monkeypatch.setattr(runner, "command", command)
    assert runner.run(args) and len(owned) == 1 and len(removed) == 5
    assert next(iter(owned))[1].endswith("-provider")
    report = json.loads(args.output.read_text())
    assert "failure" not in report and "inspection unavailable" in report["cleanup_errors"][0]


def test_interrupt_during_log_retention_still_removes_verified_owned_containers(tmp_path, monkeypatch):
    args, _, owned, removed = _fake_resource_experiment(tmp_path, monkeypatch)

    def interrupted(*a, **k):
        raise KeyboardInterrupt("log retention interrupted")

    monkeypatch.setattr(runner.subprocess, "run", interrupted)
    assert runner.run(args) and not owned and len(removed) == 6
    report = json.loads(args.output.read_text())
    assert len(report["cleanup_errors"]) == 3
    assert all("KeyboardInterrupt" in error for error in report["cleanup_errors"])


def test_failed_final_report_leaves_only_failed_cleanup_pending_receipt(tmp_path, monkeypatch, capsys):
    args, _, owned, _ = _fake_resource_experiment(tmp_path, monkeypatch)
    original_write = runner.atomic_json
    count = 0

    def write(*a, **k):
        nonlocal count
        count += 1
        if count == 2:
            raise PermissionError("final report unavailable")
        return original_write(*a, **k)

    monkeypatch.setattr(runner, "atomic_json", write)
    assert runner.run(args) and not owned
    retained = json.loads(args.output.read_text())
    assert retained["verdict"] == "FAIL" and retained["cleanup_pending"]
    final = json.loads(capsys.readouterr().err)["report"]
    assert final["verdict"] == "FAIL" and not final["cleanup_pending"]


def _exercise_foreign_cleanup(tmp_path, monkeypatch, *, kind, changed):
    args, events, owned, removed = _fake_resource_experiment(tmp_path, monkeypatch)
    original_command = runner.command
    original_write = runner.atomic_json
    cleaning = False
    target = None
    target_identities = set()

    def write(*a, **k):
        nonlocal cleaning
        cleaning = True
        return original_write(*a, **k)

    def command(*argv, **kwargs):
        nonlocal target
        raw = original_command(*argv, **kwargs)
        inspected_kind = ("container" if argv[1] == "inspect" else argv[1]
                          if argv[1:3] in (("volume", "inspect"), ("network", "inspect")) else None)
        if not cleaning or inspected_kind != kind or (target is not None and argv[-1] != target):
            return raw
        target = argv[-1]
        value = json.loads(raw)[0]
        target_identities.add(target if kind == "volume" else value["Id"])
        if changed == "unobservable":
            raise PermissionError("ownership inspection unavailable")
        if changed == "malformed":
            return '{"not":"native inspection"}'
        labels = value["Config"]["Labels"] if kind == "container" else value["Labels"]
        if changed == "owner":
            labels[runner.OWNER_LABEL] = "another-run"
        elif changed == "missing_owner":
            labels.clear()
        elif changed == "name":
            value["Name"] += "-replaced"
        elif changed == "identity":
            value["CreatedAt" if kind == "volume" else "Id"] = (
                "2026-12-03T00:00:01Z" if kind == "volume" else "f" * 64)
            if kind != "volume":
                target_identities.add(value["Id"])
        elif changed == "image":
            value["Image"] = "another-image"
        return json.dumps([value])

    monkeypatch.setattr(runner, "atomic_json", write)
    monkeypatch.setattr(runner, "command", command)
    result = runner.run(args)
    assert target is not None
    removal = ("rm",) if kind == "container" else (kind, "rm")
    assert not any(argv[1:1 + len(removal)] == removal and argv[-1] in target_identities
                   for argv in events), "cleanup removed a foreign or unverified resource"
    assert result and (kind, target) in owned
    report = json.loads(args.output.read_text())
    assert report["verdict"] == "FAIL" and len(report["cleanup_errors"]) == 1
    return events


@pytest.mark.parametrize("kind", ["container", "volume", "network"])
@pytest.mark.parametrize("changed", ["owner", "missing_owner", "name", "identity", "malformed", "unobservable"])
def test_cleanup_refuses_foreign_replaced_or_unobservable_resources(tmp_path, monkeypatch, kind, changed):
    _exercise_foreign_cleanup(tmp_path, monkeypatch, kind=kind, changed=changed)


def test_cleanup_refuses_container_with_changed_image(tmp_path, monkeypatch):
    _exercise_foreign_cleanup(tmp_path, monkeypatch, kind="container", changed="image")


@pytest.mark.parametrize("kind", ["container", "volume", "network"])
def test_creation_name_collision_never_deletes_the_foreign_resource(tmp_path, monkeypatch, kind):
    args, events, owned, _ = _fake_resource_experiment(tmp_path, monkeypatch)
    original_command = runner.command
    collision = None

    def command(*argv, **kwargs):
        nonlocal collision
        creation_kind = ("container" if argv[1:2] == ("run",) else argv[1]
                         if argv[1:3] in (("volume", "create"), ("network", "create")) else None)
        if creation_kind == kind and collision is None:
            collision = argv[argv.index("--name") + 1] if kind == "container" else argv[-1]
            raise RuntimeError("name already used by foreign resource")
        inspected_kind = ("container" if argv[1] == "inspect" else argv[1]
                          if argv[1:3] in (("volume", "inspect"), ("network", "inspect")) else None)
        if collision is not None and inspected_kind == kind and argv[-1] == collision:
            return json.dumps([dict(Name="/" + collision if kind == "container" else collision,
                Id="e" * 64, CreatedAt="2026-12-02T00:00:00Z", Image="postgres-image",
                Labels={runner.OWNER_LABEL: "foreign"}, Config=dict(Labels={runner.OWNER_LABEL: "foreign"}))])
        return original_command(*argv, **kwargs)

    monkeypatch.setattr(runner, "command", command)
    assert runner.run(args) and not owned and collision is not None
    removal = ("rm",) if kind == "container" else (kind, "rm")
    assert not any(argv[1:1 + len(removal)] == removal and argv[-1] in (collision, "e" * 64)
                   for argv in events), "cleanup removed the foreign collision resource"
    report = json.loads(args.output.read_text())
    assert "name already used" in report["failure"]
    assert any("resource ownership changed" in error for error in report["cleanup_errors"])


def test_verified_container_removal_uses_immutable_identity(tmp_path, monkeypatch):
    args, events, owned, _ = _fake_resource_experiment(tmp_path, monkeypatch)
    assert not runner.run(args) and not owned
    removals = [argv[-1] for argv in events if argv[1:2] == ("rm",)]
    assert len(removals) == 3 and all(len(value) == 64 for value in removals)


def _exercise_admission_refusal(tmp_path, monkeypatch, launch, host="linux"):
    args, events, owned, removed = _fake_resource_experiment(tmp_path, monkeypatch)
    observations = []

    def observe():
        observations.append(len(observations) + 1)
        events.append(("observe",))
        available = (16 if len(observations) < launch else 0) * runner.GIB
        return dict(linux_available_bytes=available if host == "linux" else 16 * runner.GIB,
                    windows=None if host == "linux" else dict(available_bytes=available,
                        total_bytes=16 * runner.GIB, paged_pool_bytes=0, nonpaged_pool_bytes=0))

    monkeypatch.setattr(runner.memory, "observe", observe)
    assert runner.run(args), "missing admission guard let a refused workload pass"
    starts = [argv for argv in events if argv[1:2] == ("run",)]
    assert len(starts) == launch - 1 and len(observations) == launch
    assert not owned
    return json.loads(args.output.read_text())


@pytest.mark.parametrize("launch", [1, 2, 3])
@pytest.mark.parametrize("host", ["linux", "windows"])
def test_each_launch_requires_fresh_headroom_and_refusal_cleans_predecessors(tmp_path, monkeypatch, launch, host):
    report = _exercise_admission_refusal(tmp_path, monkeypatch, launch, host)
    assert f"ADDITIONAL_WORK_{host.upper()}_MEMORY_PRESSURE" in report["failure"]
    assert [item["budget_bytes"] for item in report["host_admissions"]] == [
        runner.GIB, 512 * 1024**2, 4 * runner.GIB][:launch]


@pytest.mark.parametrize("host_counter", [None, {}, {"available_bytes": 1}])
def test_missing_or_incomplete_windows_evidence_refuses_before_container_launch(tmp_path, monkeypatch, host_counter):
    from types import SimpleNamespace
    observe = runner.memory.observe
    args, events, owned, _ = _fake_resource_experiment(tmp_path, monkeypatch)

    def read(name):
        return "MemAvailable: 16777216 kB\n" if name == "/proc/meminfo" else "microsoft-standard-WSL2"

    monkeypatch.setattr(runner.memory, "observe", lambda: observe(read_text=read,
        run=lambda *a, **k: SimpleNamespace(stdout=json.dumps(host_counter))))
    assert runner.run(args) and not owned
    assert not any(argv[1:2] == ("run",) for argv in events)
    assert "ADDITIONAL_WORK_HOST_MEMORY_UNMEASURED" in json.loads(args.output.read_text())["failure"]


def test_native_windows_without_linux_guest_counters_refuses_and_cleans_owned_metadata(tmp_path, monkeypatch):
    observe = runner.memory.observe
    args, events, owned, removed = _fake_resource_experiment(tmp_path, monkeypatch)
    reads = []

    def missing_proc(name):
        reads.append(name)
        raise FileNotFoundError(name)

    def no_counter_substitution(*a, **k):
        raise AssertionError("Windows physical counters cannot invent Linux guest capacity")

    monkeypatch.setattr(runner.memory, "observe", lambda: observe(
        read_text=missing_proc, run=no_counter_substitution))
    assert runner.run(args) and not owned
    assert reads == ["/proc/meminfo"]
    assert not any(argv[1:2] == ("run",) for argv in events)
    assert len(removed) == 3, "refused launch left owned volumes or network"
    report = json.loads(args.output.read_text())
    assert "ADDITIONAL_WORK_HOST_MEMORY_UNMEASURED" in report["failure"]


def test_report_cleanup_guard_removal_is_detected(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_write_report", lambda output, report: runner.atomic_json(output, report))
    with pytest.raises(AssertionError, match="report error escaped"):
        _exercise_report_write_failure(tmp_path, monkeypatch, error=PermissionError)


def test_admission_guard_removal_is_detected(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_admit_container", lambda *a: None)
    with pytest.raises(AssertionError, match="missing admission guard"):
        _exercise_admission_refusal(tmp_path, monkeypatch, 2)


def test_cleanup_ownership_guard_removal_is_detected(tmp_path, monkeypatch):
    def unguarded(kind, name, owner, **kwargs):
        argv = ("docker", "inspect", name) if kind == "container" else ("docker", kind, "inspect", name)
        return json.loads(runner.command(*argv, check=False))[0]

    monkeypatch.setattr(runner, "_owned_resource", unguarded)
    with pytest.raises(AssertionError, match="cleanup removed a foreign"):
        _exercise_foreign_cleanup(tmp_path, monkeypatch, kind="container", changed="owner")
