"""Fail closed before importing a caller-selected module or a private frame."""
from io import BytesIO
import json

import pytest

from aegis_backup import archive, archive_commit, roth_guest
from aegis_roth import guest


def part(rows):
    return len(rows).to_bytes(4) + b"".join(
        len(name).to_bytes(1) + name + len(data).to_bytes(4) + data for name, data in rows)


def request(header, *sets):
    data = json.dumps(header).encode()
    return BytesIO(len(data).to_bytes(2) + data + b"".join(part(items) for items in sets))


@pytest.mark.parametrize("name", [b"..", b"../token", b"current.json", b"inventory.json", b"x.aegis",
                                  b"foo.py", b"001\\bad", b"accounts", b"provider.py"])
def test_no_private_or_unexpected_files(tmp_path, name):
    with pytest.raises(ValueError):
        guest.receive(BytesIO(part([(name, b"x")])), tmp_path / "day", guest.OBJECT.fullmatch, [1024])


@pytest.mark.parametrize("payload", [b"\x00", part([(b"x", b"")]), part([(b"x", b"abcd")]),
                                     part([(b"x", b"x")])[:-1], part([(b"x", b"y"), (b"x", b"z")])])
def test_refuse_truncation_aliases_and_excess(tmp_path, payload):
    with pytest.raises((ValueError, FileExistsError)):
        guest.receive(BytesIO(payload), tmp_path / "work", {"x"}.__contains__, [3])


def test_clock_and_holds():
    receipt = dict(close="2026-12-31", books=63, voters=60, trading_enabled=False, recovery_hold=True,
                   status="verified", target=0.55)
    row = guest.describe(receipt)
    assert row["next"] == "2027-01-04"
    assert row["deadline"] == int(guest.datetime.fromisoformat("2027-01-04T21:45:00+00:00").timestamp()*1000)
    for change in (dict(trading_enabled=0), dict(recovery_hold=False), dict(status="retained"),
                   dict(voters=61), dict(books=59), dict(target=True)):
        with pytest.raises(ValueError):
            guest.describe(receipt | change)


def test_probe_needs_valid_assets_and_correct_historical_session(monkeypatch):
    from types import SimpleNamespace
    from deploy import aegis_context
    from stocker_batch import figi

    data = SimpleNamespace(listings=lambda: b"[]", market=lambda path: path)
    monkeypatch.setattr(figi, "inventory", lambda rows: rows)
    with pytest.raises(ValueError):
        guest.check_access(data, guest.date(2026, 12, 30))
    data.listings = lambda: b'[{"status":"active","class":"us_equity"}]'
    monkeypatch.setattr(aegis_context, "_bars", lambda path, prior, day:
                        "feed=sip" in path and prior == guest.date(2026, 12, 29) and day == guest.date(2026, 12, 30))
    assert guest.check_access(data, guest.date(2026, 12, 30)) == dict(status="observed", close="2026-12-30")
    with pytest.raises(ValueError):
        guest.check_access(data, guest.date(2026, 12, 29))
    data.listings = lambda: b'[{"status":"active","class":"us_equity"},{"status":"inactive","class":"us_equity"}]'
    with pytest.raises(ValueError):
        guest.check_access(data, guest.date(2026, 12, 30))


def test_seed_or_restore_pipe(monkeypatch, tmp_path):
    pins = dict(close="2026-12-30", shared_sha256="a"*64, lineage="b"*64)
    receipt = dict(**pins, books=63, voters=60, trading_enabled=False, recovery_hold=True,
                   status="verified", target=0.55)
    path = tmp_path / "inputs/shared"
    path.mkdir(parents=True)
    (path / "aegis-archive.role").write_bytes(b"role")
    monkeypatch.setattr(guest, "HOME", tmp_path)
    monkeypatch.setattr(roth_guest, "_pins", lambda path: pins)
    monkeypatch.setattr(archive_commit, "select", lambda *args: receipt)
    monkeypatch.setattr(guest, "members", lambda *args: {"aegis-archive.role"})
    calls = []
    def restore(shared, digest, lineage):
        calls.append((digest, lineage))
        return receipt
    monkeypatch.setattr(archive, "restore", restore)
    files = [(b"aegis-archive.role", b"role")]
    def attempt(i, action, header, *sets):
        root = tmp_path / str(i)
        root.mkdir()
        result = BytesIO()
        guest.run(root, action, request(header, *sets), result)
        return result.getvalue()
    header = {"pins": pins}
    for i, (bad, sets) in enumerate([
        (header | {"provider": {}}, ([], [], [])), (header, ([(b"advance.py", b"code")], [], [])),
        (header, ([], files, [])), (header, ([], [], [(b"day.json", b"day")])),
        ({"pins": pins | {"lineage": "c"*64}}, ([], [], [])),
    ]):
        with pytest.raises(ValueError):
            attempt(i, "seed", bad, *sets)
    assert not calls
    for i, action, supplied, returned in ((6, "seed", [], files), (7, "restore", files, [])):
        raw = attempt(i, action, header, [], supplied, [])
        length = int.from_bytes(raw[:4])
        assert json.loads(raw[4:4+length]) == guest.describe(receipt)
        assert raw[4+length:] == part(returned)
    assert calls == [(pins["shared_sha256"], pins["lineage"])] * 2
