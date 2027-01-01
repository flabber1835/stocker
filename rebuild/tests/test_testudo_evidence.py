"""Immutable observations are independent of the close and recoverable without a provider."""

from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import testudo_evidence as evidence, testudo_repair
from stocker_batch.planning import PlanningRefused
from test_figi_cache import journal
from test_rc1_daily import DAY, START, daily, job, prices, provided, response


@pytest.fixture
def archive(disposable_databases, journal, provided, monkeypatch):
    clock = Mock()
    clock.now.return_value = START + timedelta(days=2)
    for module in (evidence, daily):
        monkeypatch.setattr(module, "datetime", clock)
    job.rc1_universe.observe(journal, DAY)
    dsn = disposable_databases()
    with psycopg.connect(dsn, autocommit=True) as archive, \
            psycopg.connect(journal, autocommit=True) as source:
        source.read_only = True
        evidence.initialize(archive)
        evidence.initialize(archive)
        yield archive, source, dsn


def test_capture_restarts_eligibility_and_exact_prices_without_source(archive, tmp_path, provided):
    db, source, dsn = archive
    terms = dict(id=str(UUID(int=72)), process_date=str(DAY), ex_date=str(DAY),
                 symbol="A", rate=Decimal("0.1250001"))
    provided._get_json.side_effect = [response(terms), response()]
    original = daily.capture_day(source, tmp_path, DAY, START, clock=lambda: START)
    raw = daily.receipt_path(tmp_path, DAY).read_bytes()
    pin = sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        evidence.append(db, source, tmp_path, DAY, receipt_sha256="a"*64)
    assert evidence.sessions(db) == {}
    digest = evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin)
    assert evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin) == digest
    assert evidence.sessions(db) == {DAY: pin}
    assert not db.execute("SELECT to_regnamespace('testudo_research') IS NOT NULL").fetchone()[0]
    source.close()
    daily.receipt_path(tmp_path, DAY).unlink()
    with psycopg.connect(dsn) as reader:
        reader.read_only = True
        observed = evidence.read(reader, DAY, expected=digest)
        assert observed.receipt_bytes == raw and observed.receipt_sha256 == pin
        assert observed.digest == digest and observed.input_digest.hex() == observed.receipt.input_sha256
        assert (observed.prices, observed.actions) == original
        assert observed.actions.groups["cash_dividends"] == [terms]
        assert observed.approval_sha256 is None and observed.predecessor is None
        assert set(observed.eligible) == {UUID(int=1)}
        assert {e.decision.status for e in observed.catalog.entries.values()} == {"eligible", "excluded", "unresolved"}
        with pytest.raises(ValueError):
            evidence.read(reader, DAY, expected="b"*64)


def test_recovery_requires_pinned_owner_evidence(archive, tmp_path, provided):
    db, source, _ = archive
    now = START + timedelta(days=1)
    provided.historical_rows.side_effect = lambda symbols, days, mode, close: prices(symbols, days, "raw", close)
    daily.recover_day(source, tmp_path, DAY, now, clock=lambda: now)
    raw = daily.receipt_path(tmp_path, DAY).read_bytes()
    pin, predecessor = sha256(raw).hexdigest(), "a"*64
    report = testudo_repair.prepare_review(source, tmp_path, close=DAY - timedelta(days=1),
                                           predecessor=predecessor, retained={}, now=now)
    approval = sha256(report).hexdigest()
    for invalid in ({}, dict(predecessor=predecessor, approval_sha256="b"*64),
                    dict(predecessor="c"*64, approval_sha256=approval)):
        with pytest.raises(PlanningRefused, match="Review the recovered"):
            evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin, **invalid)
        assert evidence.sessions(db) == {}
    digest = evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin,
                             predecessor=predecessor, approval_sha256=approval)
    retained = evidence.read(db, DAY, expected=digest)
    assert retained.approval_sha256 == approval and retained.predecessor == predecessor
    assert retained.receipt.version == "rc1-daily-recovered-1" and retained.receipt.captured_at == now


def test_changed_day_mutations_and_cross_database_access_fail_closed(archive, tmp_path):
    db, source, _ = archive
    daily.capture_day(source, tmp_path, DAY, START, clock=lambda: START)
    path = daily.receipt_path(tmp_path, DAY)
    raw = path.read_bytes()
    pin = sha256(raw).hexdigest()
    with db.transaction(), pytest.raises(ValueError):
        evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin)
    with pytest.raises(ValueError):
        evidence.initialize(source)
    with pytest.raises(ValueError):
        evidence.append(source, source, tmp_path, DAY, receipt_sha256=pin)
    digest = evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin)
    changed = daily.Receipt.model_validate_json(raw).model_copy(update={"captured_at": START + timedelta(seconds=1)})
    path.write_bytes(changed.encode())
    with pytest.raises(PlanningRefused):
        evidence.append(db, source, tmp_path, DAY, receipt_sha256=sha256(changed.encode()).hexdigest())
    for query in ("UPDATE testudo_evidence.days SET digest='bad'", "DELETE FROM testudo_evidence.days",
                  "TRUNCATE testudo_evidence.days"):
        with pytest.raises(psycopg.errors.RaiseException):
            db.execute(query)
    assert evidence.read(db, DAY, expected=digest).receipt_bytes == raw


def test_import_requires_isolated_source_and_single_catalog_read(archive, tmp_path, journal, monkeypatch):
    db, source, _ = archive
    daily.capture_day(source, tmp_path, DAY, START, clock=lambda: START)
    pin = sha256(daily.receipt_path(tmp_path, DAY).read_bytes()).hexdigest()
    inventory = Mock(wraps=evidence.rc1_collect.inventory)
    monkeypatch.setattr(evidence.rc1_collect, "inventory", inventory)
    with psycopg.connect(journal, autocommit=True) as competing:
        testudo_repair.rc1_rehearsal.lock_rehearsal(competing)
        with pytest.raises(PlanningRefused, match="Another rehearsal"):
            evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin)
        assert evidence.sessions(db) == {}
        inventory.assert_not_called()
        # Closing the client can return before its backend releases session locks.
        # Keep the connection open so an unsuccessful unlock cannot pass by teardown.
        unlocked = competing.execute("SELECT pg_advisory_unlock(721503, 1)").fetchone()
        assert unlocked == (True,)
        evidence.append(db, source, tmp_path, DAY, receipt_sha256=pin)
        inventory.assert_called_once_with(source, DAY)


def test_offline_quote_checks_reject_malformed_or_missing_marks(archive, tmp_path):
    _, source, _ = archive
    prices, _ = daily.capture_day(source, tmp_path, DAY, START, clock=lambda: START)
    evidence._quotes(prices, DAY, {"A"})
    symbol = prices.equities["A"]
    bar, = symbol.bars
    for ticker, change in (
        ("A", dict(bars=())), ("A", dict(bars=(bar, bar))),
        ("A", dict(bars=(bar.model_copy(update={"session": DAY - timedelta(days=1)}),))),
        ("A", dict(raw_open=None)), ("A", dict(signal_open=100 * symbol.signal_open)),
        ("BIL", dict(bars=(None,), raw_open=None, signal_open=None)),
    ):
        original = prices.equities[ticker]
        prices.equities[ticker] = original.model_copy(update=change)
        with pytest.raises(PlanningRefused):
            evidence._quotes(prices, DAY, {"A"})
        prices.equities[ticker] = original
