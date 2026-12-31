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
    assert guest.describe(receipt | {"books": 64})["books"] == 64
    assert row["next"] == "2027-01-04"
    assert row["deadline"] == int(guest.datetime.fromisoformat("2027-01-04T21:45:00+00:00").timestamp()*1000)
    for change in (dict(trading_enabled=0), dict(recovery_hold=False), dict(status="retained"),
                   dict(voters=61), dict(books=59), dict(target=True)):
        with pytest.raises(ValueError):
            guest.describe(receipt | change)


def test_capture_deadline_tracks_holiday_and_early_close():
    day, deadline = guest.following(guest.date(2026, 11, 25))
    assert day == "2026-11-27"
    assert deadline == int(guest.datetime.fromisoformat("2026-11-27T18:45:00+00:00").timestamp() * 1000)


def test_public_labels_can_only_accompany_a_complete_transient_day(tmp_path):
    for name in guest.DAY:
        (tmp_path / name).write_bytes(b"day")
    for names, labels in (({"day.json"}, b"{}"), (guest.DAY, b"x" * (2**21 + 1))):
        with pytest.raises(ValueError):
            guest.send(BytesIO(), {}, tmp_path, names, labels=labels)
    stream = BytesIO()
    guest.send(stream, {}, tmp_path, guest.DAY, labels=b"{}")
    stream.seek(6)
    rows = guest.receive(stream, tmp_path / "received", lambda n: n in guest.DAY | {"labels.json"}, [100])
    assert (rows / "labels.json").read_bytes() == b"{}" and not (tmp_path / "labels.json").exists()


@pytest.mark.parametrize("probe,partial", [(True, False), (False, True)])
def test_probe_rejects_issuer_data_and_capture_rejects_partial_predecessor(tmp_path, probe, partial):
    header = {"pins": dict(close="2026-12-30", shared_sha256="a"*64, lineage="b"*64),
              "probe": probe, "provider": {}}
    modules = [(name, b"dummy") for name in (b"collect.py", b"provider.py", b"issuer-reference.json")]
    with pytest.raises(ValueError):
        guest.run(tmp_path, "collect", request(header, modules, [], [(b"day.json", b"day")] if partial else []),
                  BytesIO())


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


def test_delta_protects_every_prefix_object_and_excludes_old_manifest():
    old = {"shared_sha256": "a"*64}
    new = {"shared_sha256": "b"*64}
    prior = {"a"*64 + ".aegis", "a"*64 + ".verified.json"}
    added = {"b"*64 + ".aegis", "b"*64 + ".verified.json", "2026-12-31.sha256", "c"*64 + ".aegis"}
    keep = {"aegis-archive.role", "2026-12-30.sha256", "d"*64 + ".aegis"}
    args = (old, new, guest.date(2026, 12, 31), "c"*64)
    assert guest.additions(keep | prior, keep | added, *args) == added
    for wrong in (keep | prior | added, added, keep, keep | added | {"other"}):
        with pytest.raises(ValueError):
            guest.additions(keep | prior, wrong, *args)


def test_ordered_oversized_seed_cannot_skip_empty_or_reorder_pages(tmp_path):
    names = {"c", "a", "b"}
    for name in names:
        (tmp_path / name).write_bytes(b"xyz")
    meta, first = guest.seed_page(tmp_path, names, 0, 6)
    last, tail = guest.seed_page(tmp_path, names, 2, 6)
    assert first == ["a", "b"] and tail == ["c"]
    assert last == meta | {"offset": 2} and meta["count"] == 3
    for offset in (-1, True, 3, 4):
        with pytest.raises(ValueError):
            guest.seed_page(tmp_path, names, offset, 6)


@pytest.mark.parametrize("action,probe,version", [
    ("collect", False, v) for v in (False, True, 0, -1, 2, 1.0, "1", None)
] + [("collect", True, 1), ("seed", False, 1), ("advance", False, 1), ("restore", False, 1)])
def test_retention_is_an_explicit_non_probe_collect_option(action, probe, version, tmp_path):
    header = {"pins": dict(close="2026-12-29", shared_sha256="a"*64, lineage="b"*64), "retention": version}
    if action == "collect":
        header.update(provider={}, probe=probe)
    output = BytesIO()
    with pytest.raises(ValueError):
        guest.run(tmp_path, action, request(header, [], [], []), output)
    assert not output.getvalue() and not list(tmp_path.iterdir())


def test_checkpoint_limits_and_short_write():
    row = dict(session="2026-12-30", receipt_sha256="a"*64, digest="b"*64)
    output = BytesIO()
    for stage, limit in (("native", 256 << 20), ("context", 16 << 20)):
        class Oversized(bytes):
            def __len__(self):
                return limit + 1

        for value in (b"", Oversized(b"small")):
            with pytest.raises(ValueError):
                guest.checkpoint(output, stage, row, value)
    with pytest.raises(ValueError):
        guest.checkpoint(output, "native", dict(row, session="x"*1024), b"payload")
    assert not output.tell()

    class Partial(BytesIO):
        def write(self, data):
            return super().write(data[:-1])

    with pytest.raises(ValueError):
        guest.checkpoint(Partial(), "native", row, b"payload")


@pytest.mark.parametrize("mode", ["probe", "capture", "queue", "advance", "retained"])
def test_complete_held_pipe_transaction(tmp_path, monkeypatch, mode):
    import sys
    from aegis_backup import envelope
    from aegis_roth import advance, provider
    from deploy import testudo_host

    # Actual binary framing, in-memory replay/provider substitutes only.
    old, new, frame, epoch = (c * 64 for c in "abcd")
    pins = dict(close="2026-12-29", shared_sha256=old, lineage="e"*64)
    receipt = dict(**pins, books=63, voters=60, trading_enabled=False, recovery_hold=True,
                   status="verified", target=0.55)
    next_day = "2026-12-30"
    current = guest.date(2026, 12, 31 if mode == "queue" else 30)
    monkeypatch.setattr(testudo_host, "_due", lambda *args: current)
    monkeypatch.setattr(archive_commit, "select", lambda *args: receipt)
    def references(shared, digest, lineage):
        if digest == old:
            return {epoch, old}, {pins["close"]}
        return {epoch, frame, new}, {pins["close"], next_day}
    monkeypatch.setattr(archive_commit, "references", references)
    monkeypatch.setattr(envelope, "frame_digest", lambda path: frame)
    shared = [(name.encode(), b"test") for name in guest.members(tmp_path, receipt)]
    modules = [(name, b"synthetic") for name in (b"collect.py", b"provider.py")]
    header = {"pins": pins, "provider": {"key": "example", "secret": "fixture"}, "probe": mode == "probe"}
    if mode == "retained":
        header["retention"] = 1
    day = [(name.encode(), b"content") for name in guest.DAY] if mode in ("advance", "queue") else []
    output = BytesIO()
    path = sys.path[:]
    if mode == "probe":
        shared = []
        monkeypatch.setattr(provider, "MarketProvider", lambda *a: "detached")
        monkeypatch.setattr(guest, "check_access", lambda stub, close: {"status": "observed", "close": str(close)})
    if mode == "advance":
        header, modules = {"pins": pins}, [(b"advance.py", b"synthetic")]
        def replay(folder, selected, incoming, due):
            assert str(due) == next_day and selected == pins
            assert {p.name for p in incoming.iterdir()} == guest.DAY
            for item in (new+".aegis", new+".verified.json", frame+".aegis"):
                (folder / item).write_bytes(b"new")
            (folder / (next_day+".sha256")).write_bytes((frame+"\n").encode())
            return dict(receipt, close=next_day, shared_sha256=new)
        monkeypatch.setattr(advance, "advance", replay)
    def capture(root, folder, selected, output, date, keys, *, pending, retain=None):
        assert (pending is not None) == (mode == "queue") and date == current
        assert (retain is not None) == (mode == "retained")
        if retain:
            for phase in ("native", "context"):
                retain(phase, dict(session=str(date), receipt_sha256="a"*64, digest="b"*64), b"market")
        for name in guest.DAY:
            (output / name).write_bytes(b"market")
        return {"digest": frame}, b"{}"
    monkeypatch.setattr(guest, "acquire", capture)
    guest.run(tmp_path, "advance" if mode == "advance" else "collect",
              request(header, modules, shared, day), output)
    assert sys.path == path
    output.seek(0)
    if mode == "retained":
        for phase in ("native", "context"):
            row = json.loads(output.read(int.from_bytes(output.read(4))))
            assert row["stage"] == phase and output.read(row["size"]) == b"market"
    result = json.loads(output.read(int.from_bytes(output.read(4))))
    if mode == "probe":
        assert result == {"status": "observed", "close": pins["close"]} and output.read() == part([])
        return
    files = guest.receive(output, tmp_path / "returned", lambda name: True, [4096])
    assert not output.read()
    if mode == "advance":
        assert result["shared_sha256"] == new
        assert {p.name for p in files.iterdir()} == {
            new+".aegis", new+".verified.json", next_day+".sha256", frame+".aegis"}
    else:
        assert result["digest"] == frame
        assert ("predecessor" in result) == (mode == "queue")
        assert {p.name for p in files.iterdir()} == guest.DAY | {"labels.json"}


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
    raw = attempt(8, "seed", header | {"offset": 0}, [], [], [])
    length = int.from_bytes(raw[:4])
    assert json.loads(raw[4:4+length])["page"]["count"] == 1
    assert raw[4+length:] == part(files)
    with pytest.raises(ValueError):
        attempt(9, "seed", header | {"offset": 1}, [], [], [])
