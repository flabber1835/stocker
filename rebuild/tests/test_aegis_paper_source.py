"""Check the opening source against a synthetic daily writer and native observations."""

from contextlib import nullcontext
from copy import deepcopy
from decimal import Decimal
import gzip
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from deploy import aegis_daily as daily, aegis_paper_source as source
from stocker_batch import aegis_books as books, aegis_journal as ledger, aegis_max as am
import test_aegis_daily as sample
from test_aegis_daily import launch


BILL = UUID(int=90)
OPENING = sample.CAL.next_session(sample.DAY).date()


def test_installed_code_checked_before_import(tmp_path, monkeypatch):
    path = tmp_path / "rebuild/deploy/aegis_daily.py"
    path.parent.mkdir(parents=True)
    ledger.write(path, b"raise AssertionError('unverified code executed')")
    monkeypatch.setattr(source, "_ROOT", tmp_path)
    with pytest.raises(ValueError):
        source._collector()
    monkeypatch.setattr(source, "_APP", source.release_digest.application(tmp_path))
    with pytest.raises(ValueError):
        source._collector()
    ledger.write(path, Path(daily.__file__).read_bytes(), cache=True)
    monkeypatch.setattr(source, "_APP", source.release_digest.application(tmp_path))
    assert Path(source._collector().__file__) == path


def _controller():
    c, reading = sample.controller()
    c.helpers = tuple(am.Helper(sample.CAL.session_offset(am.START, -i).date(), prior=i)
                      for i in range(120, 60, -1))
    return c, reading


@pytest.fixture
def accepted(tmp_path, monkeypatch, launch):
    original, record = launch
    state = ledger.unpack(original)
    c, reading = _controller()
    for h in c.helpers:
        state["books"][str(h.start)] = state["books"][books.MAIN]
    seed = gzip.compress(ledger.serialize(state))
    for item in record.eligible.values():
        item.since = am.START
    bill = NS(asset=NS(asset_id=BILL, ticker="BIL"),
              decision=NS(status="excluded", composite="co", share_class="cl", broad="ETF"))
    record.catalog.entries = {**record.eligible, BILL: bill}
    bar = NS(session=sample.DAY, volume=500., raw_close=Decimal("90.00"))
    record.prices.equities["BIL"] = NS(bars=(bar,))
    previous = sample.actions(am.START)
    start = ledger.restore(tmp_path, seed, sample.ANCHOR, c, reading, {}, {})
    tip = ledger.append(tmp_path, start, c, record, previous, b"market", sample.decode)
    status = dict(profile=ledger.VERSION, session=str(sample.DAY), next_open=str(OPENING),
                  lineage=tip.lineage, voters=60, trading_enabled=False, target=tip.reading.target, days=1)
    ledger.write(tmp_path / "status.json", ledger.encode(status))
    for name in ("identity.json", ".writer.lock", "seed.json.gz", "initial-actions.json", "snapshot"):
        ledger.write(tmp_path / name, b"test")
    db = NS(read_only=False, autocommit=True, execute=lambda q: NS(fetchone=lambda: ("on",)))
    monkeypatch.setattr(source, "_ROOT", tmp_path)
    monkeypatch.setattr(source, "_ANCHOR", sample.ANCHOR)
    monkeypatch.setattr(source, "_collector", lambda: daily)
    monkeypatch.setattr(source.testudo_host, "_disabled", lambda state: {"certified_for_trading": False})
    monkeypatch.setattr(daily, "WORK", tmp_path)
    monkeypatch.setattr(daily, "RECOVERY", tmp_path / "retained")
    daily._archive(tmp_path, tip)
    monkeypatch.setattr(daily, "FIRST", am.START)
    monkeypatch.setattr(daily, "SNAPSHOT", tmp_path / "snapshot")
    monkeypatch.setattr(daily, "_guard", lambda: None)
    monkeypatch.setattr(daily, "_installed", lambda: (seed, previous, sample.ANCHOR))
    monkeypatch.setattr(daily, "_reader", lambda: nullcontext(db))
    monkeypatch.setattr(daily.aegis_max, "checked", lambda path: _controller())
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda db: {sample.DAY: sample.RECEIPT})
    monkeypatch.setattr(daily.testudo_ingest, "lookup", lambda db, day: record)
    monkeypatch.setattr(daily.aegis_context, "decode", sample.decode)
    monkeypatch.setattr(ledger, "write", lambda *args, **kw: pytest.fail("no repairs during opening"))
    return tip, record


def test_continuation_rebuilds_the_latest_transition_and_proves_prior_cache(tmp_path, monkeypatch, accepted):
    # The fixture refuses all disk writes during dispatch. Prepare a second close before entering it.
    from stocker_batch import aegis_market

    first, record = accepted
    db = daily._reader().enter_result
    ctrl, reading = _controller()
    seed, prior, anchor = daily._installed()
    receipts = {sample.DAY: sample.RECEIPT, OPENING: "d" * 64}
    digests = {sample.DAY: sample.OBS, OPENING: "e" * 64}
    tip = ledger.restore(tmp_path, seed, anchor, ctrl, reading, receipts, digests, repair=False)
    second = deepcopy(record)
    second.receipt.session = second.catalog.session = OPENING
    second.receipt_sha256, second.digest = receipts[OPENING], digests[OPENING]
    second.prices.sessions = (OPENING,)
    second.actions = sample.actions(OPENING)
    for quote in second.prices.equities.values():
        quote.bars[0].session = OPENING

    def decode(payload, day, rec):
        if day == sample.DAY:
            return sample.decode(payload, day, rec)
        assert payload == b"second"
        o = aegis_market.Observation(session=day, prior_spy_close=101., prior_bil_close=90., spy_close=102.,
                                     spy_cash=0., bil_open=90., bil_close=90., bil_cash=0., bil_ratio=1.)
        return o, {sample.CAL.session_offset(day, -n).date(): 410 for n in (2, 128)}

    def write(path, data, **kw):
        path.write_bytes(data)
        path.chmod(0o600)

    with monkeypatch.context() as m:
        m.setattr(ledger, "write", write)
        latest = ledger.append(tmp_path, tip, ctrl, second, record.actions, b"second", decode)
        daily._archive(tmp_path, latest)
        tomorrow = latest.reading.next_open
        status = dict(profile=ledger.VERSION, session=str(OPENING), next_open=str(tomorrow),
                      lineage=latest.lineage, voters=60, trading_enabled=False, target=latest.reading.target, days=2)
        write(tmp_path / "status.json", ledger.encode(status))
    monkeypatch.setattr(daily.aegis_context, "decode", decode)
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda _: receipts)
    monkeypatch.setattr(daily.testudo_ingest, "lookup", lambda _, day: record if day == sample.DAY else second)
    db.execute = lambda q: NS(fetchone=lambda: ("on",)) if q.startswith("SHOW") else digests.items()
    with source.locked(tomorrow, BILL) as full:
        assert full.parent == first.lineage
    with source.locked(tomorrow, BILL, continuation=True) as incremental:
        assert full == incremental
    previous = tmp_path / "previous.gz"
    previous.write_bytes(b"x" * 64 + previous.read_bytes()[64:])
    with pytest.raises(ValueError), source.locked(tomorrow, BILL, continuation=True):
        pytest.fail("accepted unrelated predecessor")


def test_verified_native_close_rechecked_while_locked(tmp_path, monkeypatch, accepted):
    tip, record = accepted
    with source.locked(OPENING, BILL) as close:
        assert close.reading == tip.reading and close.reading.voters == 60
        assert close.lineage == tip.lineage and close.parent == sample.ANCHOR
        assert close.receipt == record.receipt_sha256 and close.nav == Decimal(50000)
        assert close.marks["BIL"].asset_id == BILL and "BIL" not in close.instruments
        assert len(close.instruments) == 20 and close.marks.keys() == close.market.securities.keys() | {"BIL"}
        monkeypatch.setenv("STOCKER_ALPACA_PAPER_KEY_ID", "test")
        source.current(close)
        with pytest.raises(ValueError):
            source.current(deepcopy(close))
        with pytest.raises(BlockingIOError), source.testudo_host._locked(tmp_path):
            pytest.fail("writer lock not held")
        (tmp_path / "ATTENTION").touch()
        with pytest.raises(ValueError):
            source.current(close)
    with pytest.raises(ValueError):
        source.current(close)


@pytest.mark.parametrize("change", ["cache", "history", "status", "opening", "asset", "receipt", "bill"])
def test_stale_or_divergent_close_never_yields(tmp_path, accepted, change):
    tip, record = accepted
    opening = OPENING
    if change == "cache":
        (tmp_path / "latest.gz").write_bytes(b"wrong")
    elif change == "history":
        (tmp_path / "history" / f"{sample.DAY}.json").write_bytes(b"{}")
    elif change == "status":
        (tmp_path / "status.json").write_bytes(b"{}")
    elif change == "opening":
        opening = sample.CAL.next_session(OPENING).date()
    elif change == "asset":
        record.catalog.entries[BILL].asset.ticker = "OTHER"
    elif change == "receipt":
        record.receipt.version = "rc1-daily-recovered-1"
    else:
        record.prices.equities["BIL"].bars[0].raw_close += 1
    with pytest.raises(ValueError), source.locked(opening, BILL):
        pytest.fail("divergent close accepted")


def test_dispatch_checks_source_and_nested_data_again(accepted, tmp_path):
    with source.locked(OPENING, BILL) as close:
        bill = close.marks.pop("BIL")
        with pytest.raises(ValueError):
            source.current(close)
        close.marks["BIL"] = bill
        source.current(close)
        (tmp_path / "status.json").write_bytes(b"{}")
        with pytest.raises(ValueError):
            source.current(close)


@pytest.mark.parametrize("folder", ["history", "context"])
def test_recovery_can_observe_missing_mirror_only(accepted, folder):
    retained = daily.RECOVERY / folder / f"{sample.DAY}.json"
    retained.unlink()
    with pytest.raises(ValueError), source.locked(OPENING, BILL):
        pytest.fail("opening without full second copy")
    with source.locked(OPENING, BILL, recovery=True) as close:
        source.current(close, recovery=True)
        with pytest.raises(ValueError):
            source.require_complete(close)
        with pytest.raises(ValueError):
            source.current(close)
    assert not retained.exists()
    (daily.WORK / folder / retained.name).write_bytes(b"changed")
    with pytest.raises(ValueError), source.locked(OPENING, BILL, recovery=True):
        pytest.fail("primary conflict permitted during recovery")


@pytest.mark.parametrize("folder", ["history", "context"])
def test_retained_conflict_stops_opening_and_recovery(accepted, folder):
    retained = daily.RECOVERY / folder / f"{sample.DAY}.json"
    with source.locked(OPENING, BILL) as close:
        retained.write_bytes(b"changed")
        with pytest.raises(ValueError):
            source.current(close)
    for recovery in (False, True):
        with pytest.raises(ValueError), source.locked(OPENING, BILL, recovery=recovery):
            pytest.fail("conflicting evidence accepted")



def test_empty_approval_requires_unchanged_recovery_copies(accepted):
    with source.locked(OPENING, BILL, recovery=True) as close:
        source.require_complete(close)
        (daily.RECOVERY / "history" / f"{sample.DAY}.json").write_bytes(b"changed")
        with pytest.raises(ValueError):
            source.require_complete(close)
