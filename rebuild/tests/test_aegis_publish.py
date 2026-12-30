"""Portable publication, NAS readback isolation and failure visibility."""

from hashlib import sha256
import json
import os
import shutil
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive, archive_lock, archive_store as store, envelope, publish
from stocker_batch import aegis_journal as log
from test_aegis_archive import PIN, generation, shared, case, launch
from test_aegis_preserve_epoch import sources


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(publish.daily, "BASE", tmp_path / "testudo")
    monkeypatch.setattr(envelope, "STAGE", tmp_path / "stage")
    root, stage = tmp_path / ".aegis-max-archive", envelope.STAGE / ("r5-" + "1" * 32)
    root.mkdir(mode=0o700)
    stage.mkdir(mode=0o700, parents=True)
    hook = []
    monkeypatch.setattr(publish, "sys", NS(flags=NS(isolated=True, dont_write_bytecode=True),
                                          executable=str(publish.daily.RUNTIME), addaudithook=hook.append))
    monkeypatch.setattr(publish, "os", NS(umask=lambda _: None, fsync=os.fsync, getuid=lambda: 1002, geteuid=lambda: 1002,
                                         environ={}))
    monkeypatch.setattr(publish, "resource", NS(RLIMIT_CORE=0, setrlimit=lambda *a: None))
    return NS(root=root, stage=stage, hook=hook, fetch=envelope.STAGE / ("fetch-" + "2" * 32 + ".aegis"))


@pytest.fixture
def stores(host):
    paths = host.root / "shared", host.root / "paper"
    for path in paths:
        path.mkdir(mode=0o700)
    return paths


@pytest.fixture
def job(host, generation, monkeypatch, tmp_path):
    g = generation
    g.expected["held"] = False
    shutil.copyfile(g.original, host.fetch)
    host.prepare = ["prepare", str(host.stage), str(host.fetch), *g.args[1:3]]
    host.day = str(g.tip.reading.session)
    payload = tmp_path / "one-day"
    payload.mkdir(mode=0o700)
    log.write(payload / "data", b"one observation")

    def export(folder, source, shadow, day):
        pin = store.put(folder, payload, day=day)
        return dict(days=[dict(session=str(day), sha256=pin)], tables={})

    monkeypatch.setattr(archive.archive_days, "export_days", export)
    return host


def _run(args, code, capsys):
    assert publish.main(args) == code
    captured = capsys.readouterr()
    assert not captured.err and len(captured.out.splitlines()) == 1
    result = json.loads(captured.out)
    assert result["trading_enabled"] is False
    if code == 1:
        assert result == dict(status="failed", trading_enabled=False)
    return result


def _check_files(job, result):
    expected = {p for p in job.stage.rglob("*") if p.is_file()}
    for row in result["files"]:
        item = job.stage / row["area"] / row["name"]
        expected.remove(item)
        assert row["bytes"] == item.stat().st_size and row["sha256"] == sha256(item.read_bytes()).hexdigest()
        if item.suffix == ".aegis":
            assert item.stem == row["sha256"]
    assert not expected


def _readback(job, result):
    stage = job.stage.with_name("r5-" + "3" * 32)
    shutil.copytree(job.stage, stage)
    args = ["verify", str(stage), *job.prepare[3:], result["shared_sha256"], result["account_sha256"]]
    return stage, args


@pytest.mark.parametrize("held", [False, True])
def test_selected_generation_recovered_without_originals(job, generation, capsys, monkeypatch, held):
    g = generation
    g.expected["held"] = held
    with store.writer(g.market, g.private):
        for path in (g.market, g.private):
            log.write(path / "stray", b"private")
            log.write(path / ("0" * 64 + ".aegis"), b"other generation")
    result = _run(job.prepare, 2 if held else 0, capsys)
    assert result["status"] == ("attention" if held else "verified")
    assert result["attention"] is held and result["close"] == job.day
    assert job.hook == [publish.portable._offline]
    _check_files(job, result)
    files = result["files"]
    assert [r["area"] for r in files] == ["Shared"] * 6 + ["Accounts/PAPER"] * 3
    assert files[0]["name"] == store.ROLE and files[4]["name"] == f"{job.day}.sha256"
    assert files[5]["name"] == result["shared_sha256"] + ".verified.json"
    assert [r["name"] for r in files[6:]] == [store.ROLE, PIN + ".aegis", g.args[1] + ".verified.json"]
    assert all(b"private" not in p.read_bytes() for p in (job.stage / "Shared").iterdir())
    _, args = _readback(job, result)
    job.root.rename(job.root.with_name("disconnected"))
    job.fetch.unlink()
    g.original.unlink()

    def verify(root, private, digest, manifest, tip, tools, *, source_sha256):
        assert private != g.private and private.is_relative_to("/var/tmp")
        assert log.read(private / f"{PIN}.aegis") == b"private fixture"
        assert source_sha256 == result["source_sha256"] and digest == result["account_sha256"]
        return g.expected.copy()

    monkeypatch.setattr(archive.archive_account, "verify_account", verify)
    recovered = _run(args, 0, capsys)
    assert recovered["status"] == "verified" and recovered["recovery_hold"] and recovered["attention"] is held
    for key in ("close", "lineage", "shared_sha256", "source_sha256", "account_sha256"):
        assert recovered[key] == result[key]


@pytest.mark.parametrize("failure", ["market-requested", "blocked-account", "held", "stale"])
def test_attention_and_market_are_never_green(job, generation, monkeypatch, capsys, failure):
    def blocked(*a, **kw):
        raise ValueError("sensitive broker evidence")

    if failure == "market-requested":
        job.prepare[0] = "prepare-market"
    elif failure == "blocked-account":
        monkeypatch.setattr(archive.recovery, "verified_account", blocked)
    else:
        generation.expected[failure] = True
    result = _run(job.prepare, 2, capsys)
    assert result["attention"] and result["source_sha256"] == job.prepare[3]
    _check_files(job, result)
    if failure in ("held", "stale"):
        assert result["status"] == "attention" and result[failure + "_at_capture"]
        assert result["account_sha256"] == PIN
    else:
        assert result["status"] == "market" and result["account_sha256"] is None
        assert {r["area"] for r in result["files"]} == {"Shared"}
        assert not (job.stage / "Accounts").exists() and "sensitive" not in str(result)
        assert ("paper" in generation.reads) == (failure == "blocked-account")


@pytest.mark.parametrize("fault", ["uncommitted", "bad-source", "wrong-lineage", "not-empty", "linked", "aliased",
                                   "other-fetch", "environment", "interpreter", "space"])
def test_reject_unsafe_jobs_before_staging(job, generation, capsys, fault, monkeypatch):
    args = job.prepare
    if fault == "uncommitted":
        generation.expected["newer_evidence"] = True
    elif fault == "bad-source":
        job.fetch.write_bytes(b"wrong fetch")
    elif fault == "wrong-lineage":
        args[4] = PIN
    elif fault == "not-empty":
        (job.stage / "old").touch()
    elif fault == "linked":
        os.link(job.fetch, job.fetch.with_name("other"))
    elif fault == "aliased":
        alias = job.stage.with_name("r5-" + "4" * 32)
        alias.symlink_to(job.stage)
        args[1] = str(alias)
    elif fault == "other-fetch":
        args[2] = str(generation.original)
    elif fault == "environment":
        publish.os.environ["PGHOST"] = "private"
    elif fault == "interpreter":
        publish.sys.flags.isolated = False
    else:
        monkeypatch.setattr(archive, "_reserve", lambda *a: (_ for _ in ()).throw(ValueError("disk")))
    _run(args, 1, capsys)
    assert {p.name for p in job.stage.iterdir()} == ({"old"} if fault == "not-empty" else set())


@pytest.mark.parametrize("fault", ["account", "manifest", "pin", "role", "extra", "linked", "receipt", "lineage"])
def test_readback_rejects_changed_files_or_wrong_independent_pins(job, capsys, fault, monkeypatch):
    result = _run(job.prepare, 0, capsys)
    stage, args = _readback(job, result)
    shared, private = stage / "Shared", stage / "Accounts/PAPER"
    if fault == "account":
        (private / f"{PIN}.aegis").write_bytes(b"wrong frame")
    elif fault == "manifest":
        (shared / (result["shared_sha256"] + ".aegis")).write_bytes(b"wrong frame")
    elif fault == "pin":
        (shared / (job.day + ".sha256")).write_text(PIN + "\n")
    elif fault == "role":
        (private / store.ROLE).write_bytes((shared / store.ROLE).read_bytes())
    elif fault == "extra":
        (shared / ("0" * 64 + ".aegis")).touch()
    elif fault == "linked":
        private.rename(stage.parent / "other")
        private.symlink_to(stage.parent / "other")
    elif fault == "receipt":
        (private / (args[2] + ".verified.json")).write_bytes(b"{}")
    else:
        args[3] = PIN
    monkeypatch.setattr(archive.archive_account, "verify_account", lambda *a, **kw: pytest.fail("reached account"))
    _run(args, 1, capsys)


def test_verified_history_is_inert_and_independently_checked(host, sources, capsys):
    source = host.root / "historical-v7"
    publish.history.preserve(*sources.args[:2], source)
    args = ["historical", str(host.stage)]
    with archive_lock.exclusive():
        _run(args, 1, capsys)
        assert not any(host.stage.iterdir())
    result = _run(args, 0, capsys)
    _check_files(host, result)
    item, = result["files"]
    assert item["area"] == "Historical"
    shutil.copyfile(host.stage / "Historical" / item["name"], host.fetch)
    source.rename(host.root / "disconnected")
    verify = ["verify-history", str(host.fetch), item["sha256"]]
    checked = _run(verify, 0, capsys)
    assert checked["sha256"] == item["sha256"] and checked["sources"] == 2
    _run([*verify[:2], PIN], 1, capsys)
    # A valid frame digest alone cannot authenticate an altered historical inventory.
    host.fetch.unlink()
    (host.root / "disconnected/research/pipeline.py").write_bytes(b"wrong material")
    verify[2] = envelope.seal(host.root / "disconnected", host.fetch)
    _run(verify, 1, capsys)


def test_changed_history_never_enters_the_outbound_plan(host, sources, capsys, monkeypatch):
    source = host.root / "historical-v7"
    publish.history.preserve(*sources.args[:2], source)
    verify = publish.history.verify

    def changed(folder):
        result = verify(folder)
        log.write(folder / "unrelated", b"private")
        return result

    monkeypatch.setattr(publish.history, "verify", changed)
    _run(["historical", str(host.stage)], 1, capsys)
    assert not any(host.stage.iterdir())


def test_stage_rechecked_after_long_split(job, capsys, monkeypatch):
    split = archive.split

    def interrupted(*args, **kwargs):
        result = split(*args, **kwargs)
        (job.stage / "unrelated").touch()
        return result

    monkeypatch.setattr(archive, "split", interrupted)
    _run(job.prepare, 1, capsys)
    assert list(job.stage.iterdir()) == [job.stage / "unrelated"]
