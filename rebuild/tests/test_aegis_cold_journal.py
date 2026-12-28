"""Build new journal files from market evidence and compare with a normal daily pass."""

from dataclasses import replace
from datetime import timedelta
import gzip
import json
from types import SimpleNamespace as NS

import pytest

from deploy import aegis_cold_journal as cold, aegis_daily as daily
from stocker_batch import aegis_books as books, aegis_journal as ledger, aegis_max as am
import test_aegis_daily as sample
from test_aegis_daily import launch
from test_aegis_paper_source import _controller


def _checked(snapshot):
    controller, reading = _controller()
    return controller, replace(reading, voters=am.SEATS)


@pytest.fixture
def case(tmp_path, launch, monkeypatch):
    original, obs = launch
    tmp_path.chmod(0o700)
    contexts = tmp_path / "context"
    contexts.chmod(0o700)
    source = ledger.unpack(original)
    for helper in _checked(None)[0].helpers:
        source["books"][str(helper.start)] = source["books"][books.MAIN]
    seed = gzip.compress(ledger.serialize(source))
    actions = ledger.encode(dict(session=str(am.START), groups={}))
    anchor = ledger.digest(ledger.encode([ledger.VERSION, daily.aegis_max.FROZEN, ledger.digest(seed),
                                          ledger.digest(actions)]))
    control = NS(receipts={}, server="on")

    def execute(sql):
        if sql == "SHOW transaction_read_only":
            return NS(fetchone=lambda: (control.server,))
        assert sql == "SELECT session, digest FROM testudo_evidence.days"
        return [(day, sample.OBS) for day in control.receipts]

    db = NS(read_only=True, autocommit=True, execute=execute)
    monkeypatch.setattr(cold.pins, "_ANCHOR", anchor)
    monkeypatch.setattr(daily, "FIRST", am.START)
    monkeypatch.setattr(daily.aegis_max, "checked", _checked)
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda _: dict(control.receipts))
    monkeypatch.setattr(daily.testudo_ingest, "lookup", lambda _, day: obs)
    monkeypatch.setattr(daily.aegis_context, "decode", sample.decode)
    monkeypatch.setattr(daily.aegis_context, "acquire", lambda *a: pytest.fail("no provider acquisition"))
    root = tmp_path / "rebuilt"
    return NS(root=root, db=db, snapshot=tmp_path / "frozen", seed=seed, actions=actions, contexts=contexts,
              control=control, obs=obs, anchor=anchor)


def rebuild(case, due=am.START):
    return cold.build(case.root, case.db, case.snapshot, case.seed, case.actions, case.contexts, due)


def stage(case):
    case.control.receipts[sample.DAY] = sample.RECEIPT
    path = case.contexts / f"{sample.DAY}.json"
    ledger.write(path, b"market")
    return path


def test_cold_boundary_without_existing_state(case):
    tip, controller = rebuild(case)
    root = case.root
    assert tip.lineage == case.anchor and tip.reading.session == am.START
    assert len(tip.state["books"]) == 61 and len(ledger._ballot(controller, tip.reading)) == 60
    assert {p.name for p in root.iterdir()} == {
        ".writer.lock", "identity.json", "status.json", "history", "context", "reviews"}
    assert all(p.stat().st_mode == (0o40700 if p.is_dir() else 0o100600) for p in root.iterdir())
    assert json.loads(ledger.read(root / "identity.json")) == dict(
        seed=ledger.digest(case.seed), actions=ledger.digest(case.actions),
        revision=cold.pins._REVISION, app=cold.pins._APP)
    expected = dict(profile=ledger.VERSION, session=str(am.START), next_open=str(sample.DAY),
                    lineage=case.anchor, voters=60, trading_enabled=False, target=tip.reading.target, days=0)
    assert ledger.read(root / "status.json") == ledger.encode(expected)
    with pytest.raises(ValueError):
        rebuild(case)
    assert ledger.read(root / "status.json") == ledger.encode(expected)


def test_complete_close_matches_normal_writer_and_restart(case, tmp_path):
    case.root.mkdir(mode=0o700)
    payload = stage(case)
    actual, controller = rebuild(case, sample.DAY)
    c, reading = _checked(None)
    tip = ledger.restore(tmp_path, case.seed, case.anchor, c, reading, {}, {})
    expected = ledger.append(tmp_path, tip, c, case.obs, sample.actions(am.START), b"market", sample.decode)
    assert actual.reading == expected.reading and actual.lineage == expected.lineage
    assert ledger.serialize(actual.state) == ledger.serialize(expected.state)
    assert controller.helpers == c.helpers
    assert ledger.read(case.root / "history" / payload.name) == ledger.read(tmp_path / "history" / payload.name)
    assert ledger.read(case.root / "latest.gz") == ledger.read(tmp_path / "latest.gz")
    assert ledger.read(case.root / "context" / payload.name) == ledger.read(payload)
    assert (case.root / "context" / payload.name).stat().st_ino != payload.stat().st_ino
    assert json.loads(ledger.read(case.root / "status.json"))["days"] == 1


@pytest.mark.parametrize("fault", ["none", "wrong-pin", "history", "missing", "conflict"])
def test_detached_recovery_requires_matching_native_archive(case, tmp_path, monkeypatch, fault):
    from deploy import aegis_detached

    stage(case)
    tip, _ = rebuild(case, sample.DAY)
    archive = tmp_path / "retained"
    monkeypatch.setattr(daily, "RECOVERY", archive)
    daily._archive(case.root, tip)
    name = f"{sample.DAY}.json"
    history = archive / "history" / name
    assert history.stat().st_ino != (case.root / "history" / name).stat().st_ino
    target = tmp_path / "independent"
    expected = tip.lineage
    if fault == "wrong-pin":
        expected = "f" * 64
    if fault == "history":
        history.write_bytes(b"wrong")
        with pytest.raises(ValueError):
            daily._archive(case.root, tip)
    if fault == "missing":
        (archive / "context" / name).unlink()
    if fault == "conflict":
        (case.root / "history" / name).write_bytes(b"conflict")
    before = (case.root / "history" / name).read_bytes()
    args = case.db, target, case.seed, case.actions, sample.DAY, expected, archive, case.root
    if fault == "none":
        assert aegis_detached.recover(*args)["dates"] == 1
        assert ledger.read(target / "latest.gz") == ledger.read(case.root / "latest.gz")
        with pytest.raises(ValueError):
            aegis_detached.recover(*args)
    else:
        with pytest.raises(ValueError):
            aegis_detached.recover(*args)
        assert not target.exists()
    assert (case.root / "history" / name).read_bytes() == before


@pytest.mark.parametrize("fault", ["seed", "actions", "server", "readonly", "autocommit", "future", "extra",
                                   "unsigned", "symlink", "missing", "gap", "receipt", "recovered", "restart"])
def test_inputs_refused_without_publishing_or_repair(case, fault, monkeypatch):
    path = stage(case)
    if fault == "seed":
        case.seed = gzip.compress(gzip.decompress(case.seed) + b" ")
    if fault == "actions":
        case.actions += b" "
    if fault == "server":
        case.control.server = "off"
    if fault == "readonly":
        case.db.read_only = False
    if fault == "autocommit":
        case.db.autocommit = False
    if fault == "future":
        case.control.receipts[sample.CAL.next_session(sample.DAY).date()] = sample.RECEIPT
    if fault == "extra":
        (case.contexts / "unexpected").touch()
    if fault == "unsigned":
        path.chmod(0o644)
    if fault == "symlink":
        path.unlink()
        path.symlink_to("absent")
    if fault == "missing":
        path.unlink()
    if fault == "gap":
        case.control.receipts.clear()
    if fault == "receipt":
        case.control.receipts[sample.DAY] = "f" * 64
    if fault == "recovered":
        case.obs.receipt.version = "rc1-daily-recovered-1"
    if fault == "restart":
        process = daily.process
        monkeypatch.setattr(daily, "process", lambda *a, **kw: replace(process(*a, **kw), lineage="f" * 64))
    with pytest.raises(ValueError):
        rebuild(case, sample.DAY)
    assert not case.root.exists() and not list(case.root.parent.glob(".cold-journal-*"))


def test_non_session_private_target_and_external_folder(case, tmp_path):
    with pytest.raises(ValueError):
        rebuild(case, am.START - timedelta(days=1))
    case.root.mkdir(mode=0o700)
    (case.root / "unrelated").write_bytes(b"preserved")
    with pytest.raises(ValueError):
        rebuild(case)
    assert (case.root / "unrelated").read_bytes() == b"preserved"
    case.root = tmp_path / "link"
    case.root.symlink_to(case.contexts, target_is_directory=True)
    with pytest.raises(ValueError):
        rebuild(case)


@pytest.mark.parametrize("fault", ["none", "later_history", "changed", "wrong_pin", "conflict",
                                   "unidentified", "unbound", "unsafe_temp"])
def test_forensic_replay_holds_valid_prefix_and_rejects_conflicts(case, tmp_path, monkeypatch, fault):
    from deploy import aegis_detached

    stage(case)
    tip, _ = rebuild(case, sample.DAY)
    archive = tmp_path / "retained"
    monkeypatch.setattr(daily, "RECOVERY", archive)
    daily._archive(case.root, tip)
    later = tip.reading.next_open
    later_name = f"{later}.json"
    pending = archive / "context" / later_name
    scratch = archive / "context" / "tmpz3hj8ble"
    ledger.write(pending, b"later")
    ledger.write(scratch, b"interrupted")
    case.control.receipts[later] = "d" * 64
    if fault == "later_history":
        # Same bytes as context to isolate the committed-history guard.
        ledger.write(archive / "history" / later_name, pending.read_bytes())
    if fault == "changed":
        ledger.write(archive / "history" / f"{sample.DAY}.json", b"changed", cache=True)
    if fault == "conflict":
        ledger.write(case.root / "context" / later_name, b"different")
    if fault == "unidentified":
        ledger.write(archive / "context" / "other", b"other")
    if fault == "unbound":
        case.control.receipts.pop(later)
    if fault == "unsafe_temp":
        scratch.chmod(0o644)
    target = tmp_path / "independent"
    expected = "f" * 64 if fault == "wrong_pin" else tip.lineage
    args = case.db, target, case.seed, case.actions, sample.DAY, expected, archive, case.root
    with pytest.raises(ValueError):
        aegis_detached.recover(*args)
    if fault == "none":
        report = aegis_detached.recover(*args, forensic=True)
        assert report["lineage"] == tip.lineage and not report["trading_enabled"]
        assert report["forensic"] == dict(temporary_files=1, later_receipts=1,
                                          uncommitted={later_name: ledger.digest(b"later")})
        assert (target / "ATTENTION").is_file() and not (target / "context" / later_name).exists()
    else:
        with pytest.raises(ValueError):
            aegis_detached.recover(*args, forensic=True)
        assert not target.exists()
    assert pending.read_bytes() == b"later" and scratch.read_bytes() == b"interrupted"
