"""Exercise the real filesystem switch with fake systemd and temporary directories."""

import os
from zipfile import ZipFile

import pytest

from deploy import aegis_cold_switch as switch

PIN = switch.log.digest(b"policy")


def make(root, data):
    for name in switch.PATHS:
        (root / name).mkdir(mode=0o700)
        switch.log.write(root / name / "file", data)
    switch.log.write(root / "paper-state/mandate.json", b"policy")


@pytest.fixture
def layout(tmp_path, monkeypatch):
    base = tmp_path / "max"
    stage = base / "stage"
    for folder in (base, base / "research", stage, stage / "research"):
        folder.mkdir(mode=0o700)
    make(stage, b"cold")
    monkeypatch.setattr(switch.timer, "BASE", base)
    monkeypatch.setattr(switch.timer, "WORK", base / "paper-state")
    events = []
    monkeypatch.setattr(switch, "control", lambda *args: events.append(args))
    monkeypatch.setattr(switch, "schedule", lambda pin, running: events.append(("active", running)))
    return base, stage, base / "backup", events


@pytest.mark.parametrize("replace", [False, True])
def test_only_verified_candidate_is_activated(layout, replace):
    base, stage, recovery, events = layout
    if replace:
        make(base, b"prior")
    sentinel = base.parent / "independent"
    sentinel.write_bytes(b"unrelated")

    def verify():
        assert switch.log.read(base / "max-switch.pending") == PIN.encode()
        assert all((base / name / "file").read_bytes() == b"cold" for name in switch.PATHS)
        assert events[-1] == ("active", False)
        events.append(("verified",))

    with switch.paused(PIN, replace=replace):
        switch.publish(base, stage, recovery, verify, replace=replace)
    assert events[-3:] == [("verified",), ("start", *switch.TIMERS), ("active", True)]
    assert all(name.startswith("aegis-max-") and name.endswith(".timer") for name in switch.TIMERS)
    assert (("stop", *switch.TIMERS) in events) == replace
    for name in switch.PATHS:
        assert not (stage / name).exists()
        if replace:
            assert (recovery / name / "file").read_bytes() == b"prior"
        else:
            assert not (recovery / name).exists()
    assert sentinel.read_bytes() == b"unrelated"
    assert not (base / "max-switch.pending").exists()


def test_reboot_fence_survives_incomplete_cutover(layout):
    base, stage, recovery, events = layout
    make(base, b"prior")
    with pytest.raises(ValueError):
        with switch.paused(PIN):
            (base / switch.PAPER_DIR).rename(recovery)
            (stage / switch.PAPER_DIR).rename(base / switch.PAPER_DIR)
            raise RuntimeError("interrupted")
    assert (base / "max-switch.pending").exists()
    with pytest.raises(ValueError):
        with switch.paused(PIN):
            pytest.fail("refuse pending intervention")
    for name, data in (switch.aegis_timer.units(switch.pins._REVISION) | switch.timer.units(switch.PAPER, PIN)).items():
        if name.endswith(".service"):
            assert b"ConditionPathExists=!" in data and b"/max-switch.pending\n" in data


@pytest.mark.parametrize("fault", ["verify", "partial", "new-hold", "old-hold", "damaged"])
def test_rollback_and_timer_interlock(layout, monkeypatch, fault):
    base, stage, recovery, events = layout
    make(base, b"prior")
    old = switch.identities()
    move = switch._move

    def inject(src, dst):
        if fault == "partial" and dst == base / switch.PAPER_DIR and src.parent == stage:
            raise RuntimeError("interrupted")
        move(src, dst)

    def verify():
        if fault.endswith("hold"):
            target = base if fault == "new-hold" else recovery
            switch.log.write(target / "paper-state/HOLD", b"stop")
        else:
            raise RuntimeError("failed verification")

    monkeypatch.setattr(switch, "_move", inject)
    with pytest.raises((RuntimeError, ValueError)):
        with switch.paused(PIN):
            if fault == "damaged":
                (base / switch.DAILY_DIR).rename(recovery)
                (stage / switch.DAILY_DIR).rename(base / switch.DAILY_DIR)
                raise RuntimeError("simulated incomplete restoration")
            switch.publish(base, stage, recovery, verify, replace=True)
    if fault != "damaged":
        assert switch.identities() == old
        assert all((base / name / "file").read_bytes() == b"prior" for name in switch.PATHS)
    assert (base / "paper-state/HOLD").exists() == fault.endswith("hold")
    assert (("start", *switch.TIMERS) in events) == (fault in ("verify", "partial"))


@pytest.mark.parametrize("fault", ["recovery", "present", "link", "bad-policy"])
def test_no_clobber_or_unauthorized_restart(layout, fault):
    base, stage, recovery, events = layout
    if fault == "recovery":
        recovery.mkdir()
    if fault == "present":
        make(base, b"unrelated")
    if fault == "link":
        (base / "paper-state").symlink_to(stage / "paper-state")
    if fault == "bad-policy":
        switch.log.write(stage / "paper-state/mandate.json", b"altered", cache=True)
    with pytest.raises((ValueError, FileExistsError)):
        with switch.paused(PIN, replace=False):
            switch.publish(base, stage, recovery, lambda: None, replace=False)
    assert not any(ev[0] == "start" for ev in events)


@pytest.mark.parametrize("fault", ["path", "app", "tag", "state"])
def test_reject_unsafe_release(tmp_path, fault):
    archive = tmp_path / "test.zip"
    member = {"path": "../bad", "state": "seed.json.gz"}.get(fault, "rebuild/deploy/example.py")
    with ZipFile(archive, "w") as z:
        z.writestr(member, b"x")
        z.writestr("APP_SHA256", PIN + "\n")
        z.writestr("REVISION", "other\n" if fault == "tag" else "tag\n")
    old = os.umask(0o077)
    try:
        with pytest.raises(ValueError):
            switch.materialize(archive, tmp_path / "target", "tag", PIN)
    finally:
        os.umask(old)
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("fault", ["override", "changed", "worker", "disabled", "timer", "display", "reload"])
def test_verify_all_units_and_idle_workers(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(switch, "UNITS", tmp_path)
    for name, data in (switch.aegis_timer.units(switch.pins._REVISION) | switch.timer.units(switch.PAPER, PIN)).items():
        switch.log.write(tmp_path / name, data)
    for suffix in switch.DISPLAY:
        monkeypatch.setitem(switch.DISPLAY, suffix, PIN)
        switch.log.write(tmp_path / ("aegis-max-display." + suffix), b"policy")
    fail = None

    def control(command, name, *args):
        assert command == "show"
        timer = name.endswith(".timer")
        active = fail == ("timer" if timer else "worker")
        fields = dict(DropInPaths="file" if fail == "override" else "", FragmentPath=str(tmp_path / name),
                      UnitFileState="disabled" if fail == "disabled" else "enabled",
                      NeedDaemonReload="yes" if fail == "reload" else "no",
                      ActiveState="active" if active else "inactive")
        return "\n".join(k + "=" + v for k, v in fields.items())

    monkeypatch.setattr(switch, "control", control)
    switch.schedule(PIN, running=False)
    fail = fault
    if fault in ("changed", "display"):
        name = "aegis-max-display.timer" if fault == "display" else "aegis-max-paper-open.service"
        switch.log.write(tmp_path / name, b"other", cache=True)
    with pytest.raises(ValueError):
        switch.schedule(PIN, running=False)


@pytest.mark.parametrize("fault", ["start", "recheck", "hold"])
def test_fence_stays_until_rearmed(layout, monkeypatch, fault):
    base, stage, recovery, _ = layout
    marker = base / "max-switch.pending"
    calls = []

    def control(action, *timers):
        assert action == "start" and list(timers) == switch.TIMERS
        assert switch.log.read(marker) == PIN.encode()
        calls.append("start")
        if fault == "start":
            raise RuntimeError

    def schedule(pin, *, running):
        if running:
            assert switch.log.read(marker) == pin.encode()
            if fault == "recheck":
                raise RuntimeError
            switch.log.write(base / "paper-state/HOLD", b"operator")

    monkeypatch.setattr(switch, "control", control)
    monkeypatch.setattr(switch, "schedule", schedule)
    with pytest.raises((RuntimeError, ValueError)), switch.paused(PIN, replace=False):
        switch.publish(base, stage, recovery, lambda: None, replace=False)
    assert calls == ["start"] and switch.log.read(marker) == PIN.encode()


@pytest.mark.parametrize("fault", ["worker", "elapsed", "empty", "past", "inactive", "failed", "trigger", "load"])
def test_running_schedule_requires_usable_timers(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(switch, "UNITS", tmp_path)
    for name, data in (switch.aegis_timer.units(switch.pins._REVISION) | switch.timer.units(switch.PAPER, PIN)).items():
        switch.log.write(tmp_path / name, data)
    for suffix in switch.DISPLAY:
        monkeypatch.setitem(switch.DISPLAY, suffix, PIN)
        switch.log.write(tmp_path / ("aegis-max-display." + suffix), b"policy")
    timer = dict(UnitFileState="enabled", LoadState="loaded", ActiveState="active", SubState="waiting",
                 Result="success", NextElapseUSecRealtime="Thu 2099-01-01 14:32:00 UTC")
    service = dict(LoadState="loaded", ActiveState="inactive", Result="success")

    def show(name):
        return {"Triggers": name[:-6] + ".service", **timer} if name.endswith(".timer") else service

    monkeypatch.setattr(switch, "_show", show)
    switch.schedule(PIN, running=True)
    if fault == "worker":
        service["ActiveState"] = "failed"
    if fault == "elapsed":
        timer["SubState"] = "elapsed"
    if fault == "empty":
        timer["NextElapseUSecRealtime"] = ""
    if fault == "past":
        timer["NextElapseUSecRealtime"] = "Mon 2001-01-01 12:00:00 UTC"
    if fault == "inactive":
        timer["SubState"] = "running"
    if fault == "failed":
        service["Result"] = "exit-code"
    if fault == "trigger":
        timer["Triggers"] = "other.service"
    if fault == "load":
        service["LoadState"] = "not-found"
    with pytest.raises(ValueError):
        switch.schedule(PIN, running=True)
