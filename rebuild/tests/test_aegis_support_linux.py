"""Exercise the owner transition with temporary files and a synthetic user manager."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from aegis_backup import support_linux as support

OWNER = "old-user"
SERVICE = "AegisSvc"
PIN = "a" * 40
UI = "b" * 40
BRIDGE = support.BRIDGE + ".timer"
NOW = 1800000000


def test_only_conditionally_poll_the_fixed_owner_application():
    units = support.render(OWNER, PIN)
    worker, timer = (v.decode() for v in units.values())
    root = "/mnt/c/Users/old-user/AppData/Local/AegisMaxBackup/app-" + PIN
    assert worker.endswith(f" -IB {root}/rebuild/aegis_backup/archive_bridge.py\n")
    assert "ConditionPathExists=/mnt/c/ProgramData/AegisMaxTransfer53/Inbox/request.json\n" in worker
    assert "TimeoutStartSec=40min\n" in worker and "Restart=no\n" in worker
    assert "OnCalendar=*-*-* *:*:00,30\n" in timer and "Persistent=false\n" in timer
    assert not any(term in worker + timer for term in ("Wants=", "Requires=", "APCA_", "broker", "paper-"))
    for bad in ("..", "bad.", "owner user", SERVICE.upper(), "com1.X", "%h"):
        with pytest.raises(ValueError):
            support.render(bad, PIN)
    with pytest.raises(ValueError):
        support.render(OWNER, "0" * 39)


def save(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)


@pytest.fixture
def host(tmp_path, monkeypatch):
    m = support
    units = tmp_path / "units"
    units.mkdir(mode=0o700)
    x = NS(events=[], active=set(m.TIMERS), fault="", checked=0, busy=set())
    original, renderer = m.destination, m.health_units.units

    def destination(user):
        return tmp_path / original(user).relative_to("/")

    def health(revision, path):
        fake = str(tmp_path).encode()
        actual = "/" + str(Path(path).relative_to(tmp_path))
        return {name: data.replace(b"/mnt/c", fake + b"/mnt/c") for name, data in renderer(revision, actual).items()}

    monkeypatch.setattr(m, "destination", destination)
    monkeypatch.setattr(m.health_units, "units", health)
    monkeypatch.setattr(m, "UNITS", units)
    monkeypatch.setattr(m, "BASE", tmp_path)
    monkeypatch.setattr(m, "ENVIRONMENT", tmp_path / "paths.env")
    monkeypatch.setattr(m, "REQUEST", tmp_path / "request.json")
    monkeypatch.setattr(m, "time", NS(time=lambda: NOW, sleep=lambda _: None))
    for user in (OWNER, SERVICE):
        destination(user).parent.mkdir(parents=True)
    home = destination(OWNER).parents[2] / "AegisMaxBackup"
    installed = home / ("app-" + PIN) / "rebuild/aegis_backup"
    installed.mkdir(parents=True)
    for name in ("support_linux.py", "archive_bridge.py"):
        save(installed / name, b"private package")
    monkeypatch.setattr(m, "__file__", str(installed / "support_linux.py"))
    monkeypatch.setattr(m.envelope, "STAGE", home / "stage")
    save(m.ENVIRONMENT, (f"PROJECTOR=/home/stocker-testudo/testudo/display/{UI}/project.py\n"
                         f"DESTINATION={destination(OWNER)}\n").encode())
    for name, data in health(UI, str(destination(OWNER).with_name("health.json"))).items():
        save(units / name, data)
    display = {k: k.encode() for k in ("service", "timer")}
    for suffix, data in display.items():
        save(units / (m.DISPLAY + "." + suffix), data)
    monkeypatch.setattr(m.cold, "DISPLAY", {k: sha256(v).hexdigest() for k, v in display.items()})

    def show(name):
        assert (units / name).is_file()
        return dict(UnitFileState="enabled", ActiveState="active" if name in x.active else "inactive",
                    Result="success", LoadState="loaded", Triggers=name.replace(".timer", ".service"))

    def verify(args, **kwargs):
        assert args[:3] == ["/usr/bin/systemd-analyze", "--user", "verify"] and kwargs["check"]
        assert {p.name for p in args[3:]} == {BRIDGE, m.BRIDGE + ".service", m.HEALTH + ".service"}
        assert all(p.read_bytes() for p in args[3:])
        x.checked += 1

    def publish(path, data):
        tmp = path.with_suffix(".pending")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)

    def control(action, *args):
        if action == "show":
            return "activating" if args[-1] in x.busy else "inactive"
        x.events.append((action, *args))
        if action == "stop":
            assert args == m.TIMERS
            x.active.difference_update(args)
        elif action in ("enable", "disable"):
            assert args == ("--now", BRIDGE)
            if action == "enable":
                x.active.add(BRIDGE)
                if x.fault == "enable":
                    raise ValueError
            else:
                x.active.remove(BRIDGE)
        elif action == "start" and args[0].endswith(".timer"):
            assert set(args) <= set(m.TIMERS)
            x.active.update(args)
        elif action == "start":
            view = Path(m.ENVIRONMENT.read_text().split("DESTINATION=")[1].strip())
            stamp = datetime.fromtimestamp(NOW - int(x.fault == "stale"), timezone.utc).isoformat()
            if args == (m.DISPLAY + ".service",):
                if x.fault != "skipped":
                    publish(view, dict(session="2027-01-08", observed=stamp, slots=[{}]*20, paper=None))
            else:
                assert args == (m.HEALTH + ".service",) and m.DISPLAY + ".timer" in x.active
                target = view.with_name("health.json")
                assert str(target) in (units / args[0]).read_text()
                if x.fault == "health":
                    raise ValueError
                publish(target, dict(observed=stamp, issues=["hold"], filled=None))
        else:
            assert action == "daemon-reload"

    monkeypatch.setattr(m, "control", control)
    monkeypatch.setattr(m.cold, "_show", show)
    monkeypatch.setattr(m, "subprocess", NS(run=verify))
    x.run = lambda action: m.switch(OWNER, PIN, action)
    x.files = lambda: {p.name: p.read_bytes() for p in [m.ENVIRONMENT, *units.iterdir()]}
    x.original = x.files()
    return x


def test_exact_switch_read_only_verification_and_reverse(host):
    x = host
    x.run("Check")
    assert x.checked == 1 and not x.events and x.files() == x.original
    x.run("Switch")
    assert x.active == {*support.TIMERS, BRIDGE}
    assert str(support.destination(SERVICE)) in support.ENVIRONMENT.read_text()
    keys = x.files()
    x.events.clear()
    x.run("Verify")
    x.run("CheckRollback")
    assert keys == x.files() and not x.events
    x.run("Rollback")
    assert x.files() == x.original and x.active == set(support.TIMERS)


@pytest.mark.parametrize("fault", ["pin", "fence", "request", "unit", "link", "timer", "package"])
def test_refuse_unproven_inputs_without_mutating(host, fault, monkeypatch):
    m = support
    if fault == "pin":
        save(m.ENVIRONMENT, m.ENVIRONMENT.read_bytes().replace(UI.encode(), PIN.encode()))
    if fault == "fence":
        (m.BASE / "max-switch.pending").touch()
    if fault == "request":
        m.REQUEST.touch()
    if fault == "unit":
        save(m.UNITS / (m.DISPLAY + ".service"), b"changed")
    if fault == "link":
        m.ENVIRONMENT.with_suffix(".alias").hardlink_to(m.ENVIRONMENT)
    if fault == "timer":
        host.active.remove(m.TIMERS[0])
    if fault == "package":
        monkeypatch.setattr(m.envelope, "STAGE", None)
    before = host.files()
    with pytest.raises(ValueError):
        host.run("Switch")
    assert host.files() == before and not host.events


@pytest.mark.parametrize("fault", ["health", "write", "enable", "busy", "stale", "skipped"])
def test_failed_install_restores_original_pair_and_timers(host, fault, monkeypatch):
    x = host
    x.fault = fault
    if fault == "busy":
        x.busy.add(support.DISPLAY + ".service")
    if fault == "skipped":
        stamp = datetime.fromtimestamp(NOW, timezone.utc).isoformat()
        data = dict(session="2027-01-08", observed=stamp, slots=[{}]*20, paper=None)
        support.destination(SERVICE).write_text(json.dumps(data))
    if fault == "write":
        real = support.replace

        def replace(path, before, after):
            if path.name == BRIDGE:
                raise ValueError
            real(path, before, after)

        monkeypatch.setattr(support, "replace", replace)
    with pytest.raises((ValueError, TimeoutError)):
        x.run("Switch")
    assert x.files() == x.original and x.active == set(support.TIMERS)


def test_rollback_is_blocked_while_busy_and_reversible_on_failure(host):
    x = host
    x.run("Switch")
    installed = x.files()
    x.busy.add(support.BRIDGE + ".service")
    with pytest.raises(ValueError):
        x.run("CheckRollback")
    with pytest.raises(ValueError):
        x.run("Rollback")
    x.busy.clear()
    x.fault = "health"
    with pytest.raises(ValueError):
        x.run("Rollback")
    assert x.files() == installed and x.active == {*support.TIMERS, BRIDGE}
    x.fault = ""
    x.run("Rollback")
    assert x.files() == x.original


def test_cannot_use_duplicate_or_stale_output(host):
    host.run("Switch")
    health = support.destination(SERVICE).with_name("health.json")
    health.write_text('{"observed":"2027-01-01T10:00:00Z","observed":"2027-01-01T10:00:00Z"}')
    with pytest.raises(ValueError, match="duplicate"):
        host.run("Verify")
    health.write_text('{"observed":"2027-01-01T10:00:00Z","issues":[],"filled":null}')
    with pytest.raises(ValueError):
        host.run("Verify")
