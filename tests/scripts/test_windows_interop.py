"""No process, capacity result or credential is invented by relay discovery."""
import inspect
import socket

import pytest

from scripts.sentinel_local_delivery import windows_interop as bridge


@pytest.fixture
def relays(tmp_path):
    root, processes = tmp_path/'WSL', tmp_path/'proc'
    root.mkdir(); root.chmod(0o700); processes.mkdir()
    sockets = []
    def add(pid, name=None):
        path = root/(str(pid)+'_interop')
        sock = socket.socket(socket.AF_UNIX); sock.bind(str(path)); sockets.append(sock)
        process = processes/str(pid); process.mkdir()
        (process/'comm').write_text(name or 'Relay(1234)\n')
        return path
    yield root, processes, add
    for sock in sockets: sock.close()


def command(relays, environment=None):
    root, processes, _ = relays
    return bridge.windows_argv(['/windows/powershell.exe', '-EncodedCommand', 'original-command'],
        root=root, processes=processes, kernel='microsoft-standard-WSL2',
        environ={} if environment is None else environment)


def test_clean_service_resolves_relay_and_keeps_original_command(relays):
    _, _, add = relays
    add(1, 'systemd\n'); add(2, 'init-systemd(Ub\n'); relay = add(882)
    assert command(relays) == ['/usr/bin/env', 'WSL_INTEROP='+str(relay),
        '/windows/powershell.exe', '-EncodedCommand', 'original-command']


def test_live_ambient_relay_is_preferred_and_other_environment_is_not_in_arguments(relays):
    _, _, add = relays
    add(882); current = add(999)
    args = command(relays, {'WSL_INTEROP':str(current), 'ALPACA_API_KEY':'private'})
    assert args[1] == 'WSL_INTEROP='+str(current) and 'private' not in repr(args)


@pytest.mark.parametrize('fault', ['missing', 'dead', 'reused', 'init', 'foreign', 'symlink'])
def test_invalid_ambient_transport_cannot_displace_a_live_relay(relays, tmp_path, fault):
    root, processes, add = relays
    expected = add(882)
    ambient = root/'999_interop'
    if fault in {'dead', 'reused', 'init'}:
        ambient = add(999, 'Relay(1234)\n' if fault == 'dead' else
            'other-process\n' if fault == 'reused' else 'systemd\n')
        if fault == 'dead': (processes/'999'/'comm').unlink()
    elif fault == 'foreign': ambient = tmp_path/'999_interop'
    elif fault == 'symlink': ambient.symlink_to(expected)
    assert command(relays, {'WSL_INTEROP':str(ambient)})[1] == 'WSL_INTEROP='+str(expected)


def test_selection_is_fresh_when_the_original_relay_exits(relays):
    _, processes, add = relays
    first = add(100); second = add(200)
    assert command(relays)[1] == 'WSL_INTEROP='+str(first)
    (processes/'100'/'comm').unlink()
    assert command(relays)[1] == 'WSL_INTEROP='+str(second)


def test_stable_low_pid_relay_precedes_transient_high_pid_relay(relays):
    _, _, add = relays
    add(1090214); stable = add(882)
    assert command(relays)[1] == 'WSL_INTEROP='+str(stable)


def test_untrusted_directory_or_foreign_socket_owner_is_refused(relays):
    root, processes, add = relays
    selected = add(882)
    assert not bridge._relay(selected, root, processes, selected.stat().st_uid+1)
    root.chmod(0o777)
    with pytest.raises(bridge.WindowsInteropUnavailable): command(relays)


def test_socket_inventory_is_bounded(relays):
    root, _, _ = relays
    for i in range(129): (root/('unrelated-'+str(i))).touch()
    with pytest.raises(bridge.WindowsInteropUnavailable): command(relays)


def test_no_relay_is_unavailable_instead_of_a_capacity_fallback(relays):
    _, _, add = relays
    add(1, 'systemd\n')
    with pytest.raises(bridge.WindowsInteropUnavailable): command(relays)


def test_native_linux_needs_no_windows_transport(relays):
    root, processes, _ = relays
    args = ['powershell.exe', 'original']
    assert bridge.windows_argv(args, kernel='native-linux', root=root,
                              processes=processes, environ={}) == args


def test_clean_service_path_resolves_only_the_known_windows_probe(relays, monkeypatch):
    root, processes, add = relays
    add(882)
    monkeypatch.setattr(bridge.shutil, 'which', lambda _: None)
    args = bridge.windows_argv(['powershell.exe', 'original'], root=root,
        processes=processes, kernel='microsoft-WSL2', environ={})
    assert args[2:] == ['/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe', 'original']
    with pytest.raises(bridge.WindowsInteropUnavailable):
        bridge.windows_argv(['unknown.exe'], root=root, processes=processes,
                           kernel='microsoft-WSL2', environ={})


def test_relay_process_guard_has_an_executed_falsifier(relays, monkeypatch):
    root, _, add = relays
    add(1, 'systemd\n')
    def refuses():
        with pytest.raises(bridge.WindowsInteropUnavailable): command(relays)
    refuses()
    source = inspect.getsource(bridge._relay)
    guard = "re.fullmatch(r'Relay\\([1-9][0-9]{0,9}\\)\\n?', name) is not None"
    assert source.count(guard) == 1
    namespace = dict(vars(bridge)); exec(source.replace(guard, 'True'), namespace)
    monkeypatch.setattr(bridge, '_relay', namespace['_relay'])
    with pytest.raises(pytest.fail.Exception, match='DID NOT RAISE'): refuses()
