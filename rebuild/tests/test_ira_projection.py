"""A held observation replays Shared without a PAPER account or settings."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import gzip
import shutil
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store, database, recovery
from aegis_ira import projection
from deploy import aegis_context
from stocker_batch import aegis_journal as log, testudo_evidence
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.postgres import canonical_json
from test_aegis_archive_replay import TOOLS, case, launch, shared
import test_aegis_daily as sample
from test_aegis_paper_source import BILL, OPENING, accepted


@pytest.mark.parametrize("fault", ["missing", "ambiguous", "unpriced", "context", "eligible",
                                   "receipt", "observation", "decision", "history"])
def test_assembly_requires_the_exact_native_day_and_unique_direct_bill(accepted, tmp_path, fault):
    tip, record = accepted
    listing = record.catalog.entries[BILL]
    bar, = record.prices.equities["BIL"].bars
    if fault == "missing":
        del record.catalog.entries[BILL]
    elif fault == "ambiguous":
        record.catalog.entries[UUID(int=91)] = listing
    elif fault == "unpriced":
        bar.volume = 0.
    elif fault == "context":
        bar.raw_close += 1
    elif fault == "eligible":
        listing.decision.status = "eligible"
    elif fault == "receipt":
        record.receipt_sha256 = "e" * 64
    elif fault == "observation":
        record.digest = "e" * 64
    elif fault == "decision":
        tip = replace(tip, reading=replace(tip.reading, affected=tip.reading.affected + 1))
    else:
        path = tmp_path / "history" / f"{sample.DAY}.json"
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(PaperReadBlocked if fault == "unpriced" else ValueError):
        projection._assemble(tmp_path, tip, record)


def test_assembled_projection_has_no_executable_or_account_fields(accepted, tmp_path):
    tip, record = accepted
    close = projection._assemble(tmp_path, tip, record)
    model = projection._model(close, "d" * 64)
    assert model.keys() == {"close", "next", "deadline", "target", "assets", "marks", "portfolio",
                            "nav", "receipt", "blocked", "lineage", "shared_sha256"}
    assert model["lineage"] == tip.lineage and model["receipt"] == sample.RECEIPT
    assert model["assets"][-1] == {"id": str(BILL), "symbol": "BIL"}
    assert len(model["assets"]) == 21 and len(canonical_json(model)) <= 512 << 10
    assert Decimal(model["target"]) == Decimal(str(tip.reading.target))
    assert model["next"] == str(OPENING) and model["close"] == str(sample.DAY)
    due = sample.CAL.session_close(OPENING).to_pydatetime() + timedelta(minutes=45)
    assert model["deadline"] == int(due.timestamp() * 1000)


def _publish(tmp_path, shared, monkeypatch):
    """Use the archive replay suite's synthetic market day and real frame format."""
    record = shared.observation
    for item in record.eligible.values():
        item.since = sample.am.START
    bill = NS(asset=NS(asset_id=BILL, ticker="BIL"),
              decision=NS(status="excluded", composite="co", share_class="cl", broad="ETF"))
    record.catalog.entries = {**record.eligible, BILL: bill}
    record.prices.equities["BIL"] = NS(bars=(NS(session=sample.DAY, volume=500., raw_close=Decimal(90)),))
    packed = gzip.compress(b"synthetic")

    def check(*args):
        assert args == (sample.DAY, sample.RECEIPT, sample.OBS, packed, b"market")

    def decode(*args):
        assert args == (sample.DAY, sample.RECEIPT, sample.OBS, b"synthetic")
        return record

    monkeypatch.setattr(archive_days, "_check", check)
    monkeypatch.setattr(testudo_evidence, "_decode", decode)
    monkeypatch.setattr(sample.daily.testudo_ingest, "sessions", testudo_evidence.sessions)
    monkeypatch.setattr(archive, "_reserve", lambda *args: None)
    monkeypatch.setattr(archive.capture, "BIN", TOOLS)
    folder = tmp_path / "shared"
    folder.mkdir(mode=0o700)
    store.role(folder, "shared", initialize=True)
    for name, data in shared.files.items():
        log.write(tmp_path / name, data)
    pins = dict(close=str(sample.DAY), lineage=shared.tip.lineage)
    with recovery._scratch() as root:
        shutil.copytree(shared.source, root / "replay")
        with database._cluster(root, TOOLS) as (socket, owner):
            with database._connect(socket, database.DATABASES["shadow"], owner, readonly=False) as db:
                testudo_evidence.initialize(db)
                db.execute("INSERT INTO testudo_evidence.days VALUES (%s,%s,%s,%s)",
                           (sample.DAY, sample.RECEIPT, sample.OBS, packed))
                digest = archive._publish(root, tmp_path, folder, pins, db)
        receipt = archive._market_result(root, shared.tip, digest)
        store._record(commit.path(folder, digest), canonical_json(receipt))
    return folder, dict(pins, shared_sha256=digest)


def test_disposable_cold_replay_rechecks_shared_selection_and_freshness(shared, tmp_path, monkeypatch):
    if not (TOOLS / "initdb").exists():
        pytest.skip("Local PostgreSQL 16 binaries unavailable")
    folder, pins = _publish(tmp_path, shared, monkeypatch)
    now = sample.CAL.session_close(sample.DAY).to_pydatetime() + timedelta(hours=1)
    monkeypatch.setattr(aegis_context, "_clock", lambda: now)
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    model = projection.project(folder, pins)
    assert all(model[key] == value for key, value in pins.items())
    assert model["assets"][-1] == {"symbol": "BIL", "id": str(BILL)}
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    with pytest.raises(ValueError):
        projection.project(folder, dict(pins, lineage="e" * 64))
    with pytest.raises(ValueError):
        projection.project(folder, dict(pins, account="unexpected"))
    log.write(folder / "unexpected", b"other generation")
    with pytest.raises(ValueError):
        projection.project(folder, pins)
    (folder / "unexpected").unlink()
    expired = sample.CAL.session_close(OPENING).to_pydatetime() + timedelta(minutes=45)
    # Passing preflight cannot authorize a result that expires during replay.
    times = iter((now, expired))
    monkeypatch.setattr(aegis_context, "_clock", lambda: next(times))
    with pytest.raises(ValueError):
        projection.project(folder, pins)
    monkeypatch.setattr(aegis_context, "_clock", lambda: expired)
    monkeypatch.setattr(archive, "_rebuild", lambda *a: pytest.fail("stale replay started"))
    with pytest.raises(ValueError):
        projection.project(folder, pins)
