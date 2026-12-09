"""Real PostgreSQL: aged evidence, controlled deletion and independent recovery."""
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from sentinel.execution import feed_actions, feed_inputs, journal, reconcile
from sentinel.execution.feed_cash import SnapshotCashInputs
from sentinel.feed import action_history, calendar, operational_snapshot as op
from sentinel.feed import retention, rolling_store, rolling_jobs as jobs, runtime_schema, store
from sentinel.feed.rolling_contract import PriceWindow
from tests.sentinel.test_operational_snapshot import enqueue, operational_source  # noqa: F401
from tests.sentinel.test_rolling_snapshot_publisher import conn, pg, source  # noqa: F401
from tests.support.rolling_source_advance import advance_source

__all__ = ['conn', 'pg', 'source', 'operational_source']

MAINTAIN = retention.maintain


@pytest.mark.parametrize('batch_rows,expected', [(7,7),(5000,128)])
def test_acquisition_price_disposal_is_bounded_and_drains(conn,batch_rows,expected):
    part='a'*64
    conn.execute("INSERT INTO sentinel_acquisition_parts(part_id,manifest) VALUES(%s,'{}')",(part,))
    with conn.cursor() as cursor:
        cursor.executemany('INSERT INTO sentinel_acquisition_prices VALUES(%s,%s,%s,%s)',
            [(part,'2026-09-14',f'ROW{i:03d}','{}') for i in range(130)])
    conn.commit()
    remaining=130
    for _ in range(20):
        with journal.writer_lock(conn),store.corpus_write_lock(conn):
            result=retention._pass(conn,batch_rows=batch_rows)
            assert result['deleted_acquisition_rows']==min(remaining,expected)
            remaining-=result['deleted_acquisition_rows']
            assert conn.execute('SELECT count(*) FROM sentinel_acquisition_prices WHERE part_id=%s',
                                (part,)).fetchone()[0]==remaining
            conn.commit()
        if not remaining:break
        assert result['more_work']
    assert remaining==0
    assert conn.execute('SELECT count(*) FROM sentinel_acquisition_parts WHERE part_id=%s',
                        (part,)).fetchone()[0]==0
    conn.rollback()


def test_removing_acquisition_disposal_cap_is_detected(conn,monkeypatch):
    monkeypatch.setattr(retention,'ACQUISITION_BATCH_ROWS',5000)
    with pytest.raises(AssertionError):
        test_acquisition_price_disposal_is_bounded_and_drains(conn,5000,128)


def test_full_reference_dates_are_bounded_before_calendar_conversion(monkeypatch):
    from types import SimpleNamespace
    rows = [('old', {'date':'1960-01-01', 'action':'dividend', 'ticker':'OLD'}, None),
            ('basis', {'date':'2026-09-04', 'action':'dividend', 'ticker':'BASIS'}, None),
            ('weekend', {'date':'2026-09-05', 'action':'dividend', 'ticker':'AAA'}, None),
            ('holiday', {'date':'2026-09-07', 'action':'dividend', 'ticker':'BBB'}, None),
            ('last', {'date':'2026-09-08', 'action':'dividend', 'ticker':'CCC'}, None),
            ('future', {'date':'2101-01-01', 'action':'dividend', 'ticker':'FUTURE'}, None)]
    refs = SimpleNamespace(actions=rows)
    calls = []
    original = calendar.session_on_or_after
    def observe(day):
        calls.append(day)
        return original(day)
    monkeypatch.setattr(calendar, 'session_on_or_after', observe)
    result = list(action_history._dated_sources(refs, start='2026-09-04', end='2026-09-08'))
    assert [r[1]['source_row_id'] for r in result] == ['weekend', 'holiday', 'last']
    assert {r[0] for r in result} == {'2026-09-08'}
    assert calls == ['2026-09-05', '2026-09-07', '2026-09-08']


def test_retained_action_scan_yields_while_skipping_old_reference_rows(monkeypatch):
    from types import SimpleNamespace
    checkpoints = []
    monkeypatch.setattr(action_history.rolling_work, 'checkpoint', lambda: checkpoints.append(True))
    refs = SimpleNamespace(actions=[('old', {'date':'1960-01-01', 'action':'dividend'}, None)]*2049)
    assert list(action_history._dated_sources(refs, start='2026-09-04', end='2026-09-08')) == []
    assert len(checkpoints) == 3


def publish(conn, data=None, monkeypatch=None):
    if data is not None:
        assert monkeypatch is not None
        current = op._current(conn)
        if current is not None and current.window_end == op.source_final_session():
            advance_source(data, monkeypatch)
    return op.prepare(conn, enqueue(conn))


def test_pinned_action_history_reuses_one_authenticated_window(conn, aged, monkeypatch):
    from sentinel.execution import action_reads
    from sentinel.feed import publication
    from sentinel.feed import readiness_scope

    begin, later, end = date(2024, 12, 13), date(2024, 12, 16), date(2026, 9, 14)
    reads = []
    read_window = action_history._read_window

    def counted_read(*args, **kwargs):
        reads.append(kwargs['with_records'])
        return read_window(*args, **kwargs)

    monkeypatch.setattr(action_history, "_read_window", counted_read)
    with feed_inputs.pinned(conn, commit=False) as pub, action_reads.read_scope(conn, pub) as history:
        whole = action_reads.lookup(conn, history=history, start=begin, end=end)
        narrow = action_reads.lookup(conn, history=history, start=later, end=end)
        assert whole('1') == Decimal(6) and narrow('1') == Decimal(3)
        assert all(event.session > later for event in narrow.scalar_events)
        assert reads == [True]
        with pytest.raises(feed_inputs.ExecutionInputsRefused, match="HISTORY_UNAVAILABLE"):
            action_reads.lookup(conn, history=history, start=end, end=begin)
        assert conn.execute("SELECT pg_advisory_unlock_shared(%s)",
                            (publication.CORPUS_LOCK_KEY,)).fetchone()[0]
        # The manifest reader also holds a transaction-level share lock.
        conn.rollback()
        with pytest.raises(publication.CorpusIncoherent, match="PIN_LOST"):
            action_reads.lookup(conn, history=history, start=begin, end=end)
        # Negative control for a cached result which ignores the active pin.
        with monkeypatch.context() as patch:
            patch.setattr(readiness_scope, "require_token", lambda *_: None)
            assert action_reads.lookup(conn, history=history, start=begin, end=end) == whole
    with pytest.raises(publication.CorpusIncoherent, match="SCOPE_EXPIRED"):
        action_reads.lookup(conn, history=history, start=begin, end=end)
    assert action_history.lookup(conn, pub, start=begin, end=end) == whole
    assert reads == [True, True, True]


def test_old_reference_does_not_block_initial_or_repeated_publication(conn, operational_source, monkeypatch):
    operational_source['ACTIONS'].append(dict(ticker='AAA', date='1960-01-01',
        action='dividend', name='old reference', value='0.125', contraticker=None, contraname=None))
    first = publish(conn)
    second = publish(conn, operational_source, monkeypatch)
    assert second['data_version'] == first['data_version'] + 1
    assert conn.execute("SELECT count(*) FROM sentinel_action_history WHERE session<'1997-01-01'").fetchone()[0] == 0


@pytest.fixture
def alpaca_action_coverage(monkeypatch):
    from copy import copy

    covered = action_history._source_covered

    def alpaca_covered(refs, symbol, day):
        action_refs = copy(refs)
        action_refs.manifest = refs.manifest.model_copy(update={'provider': 'ALPACA_OPENFIGI'})
        return covered(action_refs, symbol, day)

    monkeypatch.setattr(action_history, '_source_covered', alpaca_covered)


def test_alpaca_action_rolloff_keeps_retained_entitlement_without_false_restriction(
        conn, operational_source, monkeypatch, alpaca_action_coverage):
    from sentinel.execution import share_units
    aged_source(operational_source, monkeypatch, '2025-01-02', actions=False)
    dividend = dict(ticker='AAA', date='2024-12-16', action='dividend', name='fixture',
        value='0.5', contraticker=None, contraname=None)
    operational_source['ACTIONS'].append(dividend)
    first = publish(conn)
    for end in ('2025-12-01', '2026-09-14'):
        aged_source(operational_source, monkeypatch, end, actions=False)
        if dividend['date'] > str(PriceWindow.through(end).start):
            operational_source['ACTIONS'].append(dividend)
        publish(conn)
    pub = op._current(conn)
    lookup = action_history.lookup(conn, pub, start=date(2024,12,13), end=date(2026,9,14))
    assert not lookup.unresolved_events
    assert share_units.material_restrictions(lookup, {'1':'AAA'}) == {}
    evidence = action_history.records(conn, version=pub.version,
        start=date(2024,12,13), end=date(2026,9,14))
    assert evidence['2024-12-16']['sources'][0]['value'] == '0.5'


def test_bulk_snapshot_delete_checks_ownership_once_and_rolls_back_mixed_batch(conn, operational_source, monkeypatch):
    from sentinel.feed.retention_schema import DDL
    monkeypatch.setattr(retention, 'maintain', lambda *_a, **_k: None)
    first, second = publish(conn), publish(conn, operational_source, monkeypatch)
    conn.commit()
    original = next(sql for sql in DDL if sql.startswith('CREATE OR REPLACE FUNCTION sentinel_retention_locks()'))
    measured = original.replace('BEGIN', 'BEGIN UPDATE deletion_guard_probe SET calls=calls+1;', 1)
    conn.execute('CREATE TEMP TABLE deletion_guard_probe(calls integer)')
    conn.execute('INSERT INTO deletion_guard_probe VALUES(0)')
    conn.execute(measured)
    conn.commit()
    try:
        with journal.writer_lock(conn), store.corpus_write_lock(conn):
            conn.execute('INSERT INTO sentinel_snapshot_retirements(candidate_id) VALUES(%s)', (first['candidate_id'],))
            conn.execute('UPDATE deletion_guard_probe SET calls=0')
            result = conn.execute('DELETE FROM sentinel_snapshot_bars WHERE candidate_id=%s', (first['candidate_id'],))
            assert result.rowcount == 600
            assert conn.execute('SELECT calls FROM deletion_guard_probe').fetchone()[0] == 1
            conn.commit()
        with pytest.raises(Exception, match='immutable'):
            with journal.writer_lock(conn), store.corpus_write_lock(conn):
                conn.execute('DELETE FROM sentinel_snapshot_benchmarks')
        assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars WHERE candidate_id=%s',
                            (second['candidate_id'],)).fetchone()[0] == 600
        assert conn.execute('SELECT count(*) FROM sentinel_snapshot_benchmarks').fetchone()[0] == 600
        conn.rollback()
        with journal.writer_lock(conn), store.corpus_write_lock(conn):
            conn.execute('UPDATE deletion_guard_probe SET calls=0')
            acquired = conn.execute('SELECT count(*) FROM sentinel_acquisition_prices').fetchone()[0]
            assert acquired >= 600
            result = conn.execute('DELETE FROM sentinel_acquisition_prices')
            assert result.rowcount == acquired
            assert conn.execute('SELECT calls FROM deletion_guard_probe').fetchone()[0] == 1
            conn.commit()
    finally:
        conn.execute(original)
        conn.commit()


def test_observed_alpaca_action_correction_survives_later_loss_of_source_coverage(
        conn, operational_source, monkeypatch, alpaca_action_coverage):
    aged_source(operational_source, monkeypatch, '2025-01-02', actions=False)
    operational_source['ACTIONS'].append(dict(ticker='AAA', date='2024-12-16',
        action='dividend', name='fixture', value='0.5', contraticker=None, contraname=None))
    publish(conn)
    for end in ('2025-01-02', '2025-12-01', '2026-09-14'):
        aged_source(operational_source, monkeypatch, end, actions=False)
        publish(conn, operational_source, monkeypatch)
        lookup = action_history.lookup(conn, op._current(conn),
            start=date(2024,12,13), end=date.fromisoformat(end))
        assert any(event.ticker == 'AAA' and event.reason == 'RETAINED_ACTION_MEANING_CHANGED'
                   for event in lookup.unresolved_events)


def aged_source(data, monkeypatch, end, *, actions=True):
    window = PriceWindow.through(end)
    first, second = '2024-12-16', '2025-09-15'
    data['refreshed'] = datetime.fromisoformat(end).replace(tzinfo=timezone.utc) + timedelta(days=1)
    monkeypatch.setattr(op, '_now', lambda: data['refreshed'] + timedelta(hours=4))
    monkeypatch.setattr(op, 'source_final_session', lambda *_: end)
    monkeypatch.setattr(calendar, 'latest_closed_session', lambda *_: end)
    for row in data['TICKERS']:
        row['firstpricedate'], row['lastpricedate'] = '2023-01-03', end
    data['SEP'] = []
    data['SFP'] = []
    for day in window.sessions:
        factor = (2 if str(day) >= first else 1) * (3 if str(day) >= second else 1) if actions else 1
        for symbol in ('AAA', 'BBB'):
            data['SEP'].append(dict(ticker=symbol, date=str(day), open='50', close='50',
                closeunadj=str(Decimal(600) / (factor if symbol == 'AAA' else 1)), volume='10000'))
        for symbol in ('SPY', 'BIL'):
            data['SFP'].append(dict(ticker=symbol, date=str(day), open='51', close='51',
                closeunadj=str(Decimal(306) / factor), closeadj='60'))
    data['ACTIONS'] = [dict(ticker=symbol, date=day, action='split', name='fixture', value=value,
                           contraticker=None, contraname=None)
                       for day, value in ((first, '2'), (second, '3')) if day <= end
                       for symbol in ('AAA', 'BIL')] if actions else []
    # Reference source authority expects a nonempty response. This old relation
    # has no scalar or material effect and lies outside retained coverage.
    data['ACTIONS'].append(dict(ticker='AAA', date='2000-01-03', action='relation', name='fixture',
                               value=None, contraticker='BBB', contraname=None))
    from sentinel.feed.source_authority.corporate_action_data import CASH_ADJUDICATION_AUTHORITIES
    data['ACTIONS'].extend(dict(ticker=r['ticker'], date=r['source_action_date'], action=r['source_action'],
        name='fixture', value=r['stale_source_amount'], contraticker=None, contraname=None)
        for r in CASH_ADJUDICATION_AUTHORITIES if r['source_action_date'] <= end)


@pytest.fixture
def aged(conn, operational_source, monkeypatch):
    for end in ('2025-01-02', '2025-12-01', '2026-09-14'):
        aged_source(operational_source, monkeypatch, end)
        result = publish(conn)
    return result


def test_old_command_and_bil_actions_survive_real_retirement_and_restart(conn, aged, monkeypatch):
    import psycopg
    # A publication may defer physical cleanup to later idle passes. Observe
    # the layout this test needs without waiting for unrelated cleanup classes.
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _now: False)
    for _ in range(10):
        rows = conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0]
        conn.rollback()
        if rows <= 600:
            break
        retention.idle_pass(conn.info.dsn)
    begin, end = date(2024, 12, 13), date(2026, 9, 14)
    lookup = feed_actions.action_lookup(conn, start=begin, end=end)
    assert lookup('1') == lookup('SENTINEL:BIL') == Decimal(6)
    assert lookup('1', since=date(2024, 12, 16)) == Decimal(3)
    assert lookup('1', since=date(2025, 9, 15)) == Decimal(1)
    from sentinel.execution.commands import Command
    from sentinel.execution.identity import CommandIdentity, DeploymentIdentity
    from sentinel.execution.contract import BrokerInstrument, Side
    from sentinel.execution.states import CommandState
    command = Command(identity=CommandIdentity(DeploymentIdentity('retention', 'sim', 'paper', 1), 'old', '1'),
        instrument=BrokerInstrument('1', 'AAA'), side=Side.BUY, quantity=Decimal(10),
        filled_quantity=Decimal(10), state=CommandState.FILLED,
        created_at=datetime(2024, 12, 13, 15, tzinfo=timezone.utc))
    before = asdict(command)
    assert reconcile.expected_book_from_commands([command], lookup) == {'1': Decimal(60)}
    assert asdict(command) == before
    evidence = action_history.records(conn, version=aged['data_version'], start=begin, end=end)
    bil = evidence['2024-12-16']['defensive']
    assert evidence['2024-12-16']['identity_rows'][0]['permaticker'] == '1'
    assert [r[0] for r in bil] == ['2024-12-13', '2024-12-16']
    assert bil[0][2] / bil[1][2] == 2
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 600
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_retirements').fetchone()[0] == 2
    conn.commit()
    with psycopg.connect(conn.info.dsn) as restarted:
        again = feed_actions.action_lookup(restarted, start=begin, end=end)
        assert again.scalar_evidence_for(['1', 'SENTINEL:BIL']) == lookup.scalar_evidence_for(['1', 'SENTINEL:BIL'])
        assert reconcile.expected_book_from_commands([command], again) == {'1': Decimal(60)}


def test_no_action_aging_needs_no_expired_prices(conn, operational_source, monkeypatch):
    for end in ('2025-01-02', '2025-12-01', '2026-09-14'):
        aged_source(operational_source, monkeypatch, end, actions=False)
        publish(conn)
    lookup = feed_actions.action_lookup(conn, start=date(2024, 12, 13), end=date(2026, 9, 14))
    assert lookup('1') == lookup('SENTINEL:BIL') == 1
    assert lookup.scalar_events == lookup.unresolved_events == ()


def test_out_of_window_correction_is_scoped_and_original_evidence_immutable(conn, aged, operational_source, monkeypatch):
    before = conn.execute('SELECT payload FROM sentinel_action_history ORDER BY session').fetchall()
    # Both source and current prices remain structurally valid; only an old
    # accepted action outside the price window changes its source terms.
    old = next(r for r in operational_source['ACTIONS'] if r['date'] == '2024-12-16' and r['ticker'] == 'AAA')
    old['value'] = '4'
    publish(conn, operational_source, monkeypatch)
    lookup = feed_actions.action_lookup(conn, start=date(2024, 12, 13), end=date(2026, 9, 14))
    assert lookup('1') == 6
    assert lookup.material_events_for(security_ids=['1'])[0].reason == 'RETAINED_ACTION_MEANING_CHANGED'
    assert lookup.material_events_for(security_ids=['2', 'SENTINEL:BIL']) == ()
    assert conn.execute('SELECT payload FROM sentinel_action_history ORDER BY session').fetchall() == before
    old['value'] = '2'
    publish(conn, operational_source, monkeypatch)
    assert not feed_actions.action_lookup(conn, start=date(2024, 12, 13), end=date(2026, 9, 14)).unresolved_events


def test_retained_cash_reader_supplies_old_entitlement_without_synthetic_cash(conn, operational_source, monkeypatch):
    aged_source(operational_source, monkeypatch, '2025-01-02', actions=False)
    dividend = dict(ticker='AAA', date='2024-12-16', action='dividend', name='fixture', value='1',
                    contraticker=None, contraname=None)
    operational_source['ACTIONS'].append(dividend)
    publish(conn)
    for end in ('2025-12-01', '2026-09-14'):
        aged_source(operational_source, monkeypatch, end, actions=False)
        operational_source['ACTIONS'].append(dividend)
        publish(conn)
    cash = SnapshotCashInputs(conn, feed_inputs.require_current(conn))
    assert '2024-12-16' in cash.days(date(2024, 12, 13), date(2026, 9, 14))
    bars = cash.bars('2024-12-16', ['1'])
    assert bars[0][0] == '1' and bars[0][-1] == 12
    assert cash.actions('2024-12-16', ['AAA'])[0][3] == '1'


def test_atomic_history_and_publication_rollback_then_lost_ack(conn, operational_source, monkeypatch):
    original = op.publication._insert_receipted_publication
    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('interrupted publication')
    monkeypatch.setattr(op.publication, '_insert_receipted_publication', fail)
    with pytest.raises(OSError, match='interrupted'):
        publish(conn)
    assert conn.execute('SELECT count(*) FROM sentinel_action_history').fetchone()[0] == 0
    assert conn.execute('SELECT count(*) FROM sentinel_action_coverage').fetchone()[0] == 0
    monkeypatch.setattr(op.publication, '_insert_receipted_publication', original)
    result = publish(conn)
    conn.commit()
    assert op.prepare(conn, result['job_id']) == result
    assert conn.execute('SELECT count(*) FROM sentinel_action_coverage').fetchone()[0] == 1


def test_current_generation_cannot_be_retired_even_by_direct_sql(conn, operational_source):
    result = publish(conn)
    conn.commit()
    with pytest.raises(Exception, match='live dependencies'):
        with journal.writer_lock(conn), store.corpus_write_lock(conn):
            conn.execute('INSERT INTO sentinel_snapshot_retirements(candidate_id) VALUES(%s)', (result['candidate_id'],))
    assert len(list(rolling_store.read_bars(conn, result['candidate_id']))) == 600


def test_reader_pin_excludes_cleanup_and_incremental_retry_finishes(conn, operational_source, monkeypatch):
    import psycopg
    monkeypatch.setattr(retention, 'maintain', lambda *_: None)
    first, second = publish(conn), publish(conn, operational_source, monkeypatch)
    conn.commit()
    with psycopg.connect(conn.info.dsn) as reader:
        with op.pinned(reader, commit=False):
            assert MAINTAIN(conn)['status'] == 'RETRY'
            assert len(list(rolling_store.read_bars(reader, first['candidate_id']))) == 600
        reader.rollback()
    step = MAINTAIN(conn, batch_rows=100)
    assert step['deleted_rows'] == 100 and step['more_work']
    deleted = step['deleted_rows']
    # Each remaining 100-row payload batch can yield once to private disposal.
    for _ in range(2 * 8):
        step = MAINTAIN(conn, batch_rows=100)
        assert step['status'] == 'COMPLETE', step
        assert 0 <= step['deleted_rows'] <= 100
        deleted += step['deleted_rows']
        if deleted == 900:
            break
    assert deleted == 900
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars WHERE candidate_id=%s', (first['candidate_id'],)).fetchone()[0] == 0
    assert len(list(rolling_store.read_bars(conn, second['candidate_id']))) == 600
    with pytest.raises(rolling_store.SnapshotStorageRefused, match='PAYLOAD_RETIRED'):
        list(rolling_store.read_bars(conn, first['candidate_id']))
    # Immutable identity/receipt survives even after its bulk data is gone.
    assert op.published(conn, first['job_id']) == first


def test_cleanup_rollback_and_failure_do_not_stop_next_publication(conn, operational_source, monkeypatch):
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _: False)
    first = publish(conn)
    original = retention._pass
    def fail(c, **kwargs):
        original(c, **kwargs)
        raise OSError('cleanup interrupted')
    monkeypatch.setattr(retention, '_pass', fail)
    second = publish(conn, operational_source, monkeypatch)
    assert second['data_version'] == 2
    assert retention.idle_pass(conn.info.dsn) is False
    assert len(list(rolling_store.read_bars(conn, first['candidate_id']))) == 600
    assert conn.execute('SELECT diagnostic FROM sentinel_snapshot_maintenance').fetchone()[0]['status'] == 'RETRY'
    conn.commit()
    monkeypatch.setattr(retention, '_pass', original)
    assert MAINTAIN(conn)['deleted_rows'] == 900
    conn.commit()
    assert MAINTAIN(conn)['deleted_rows'] == 0


def test_repeated_publications_bound_bulk_storage_and_preserve_failed_attempts(conn, operational_source, monkeypatch):
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _: False)
    first = publish(conn)
    for _ in range(4):
        latest = publish(conn, operational_source, monkeypatch)
    conn.commit()
    # Exercise the bounded idle passes before checking storage convergence.
    for _ in range(10):
        if conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 600:
            break
        conn.rollback()
        retention.idle_pass(conn.info.dsn)
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 600
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_jobs').fetchone()[0] == 5
    assert conn.execute('SELECT count(*) FROM sentinel_corpus_publications').fetchone()[0] == 5
    assert latest['data_version'] == 5
    assert op.published(conn, first['job_id']) == first
    runtime_schema.require_feed_schema(conn)


def test_missing_retained_event_cannot_become_no_action(conn, aged):
    conn.execute('SET LOCAL session_replication_role=replica')
    conn.execute("DELETE FROM sentinel_action_history WHERE session='2024-12-16'")
    conn.commit()
    with pytest.raises(ValueError, match='EVIDENCE_CORRUPT'):
        feed_actions.action_lookup(conn, start=date(2024, 12, 13), end=date(2026, 9, 14))


def test_multi_day_action_window_reads_each_full_parent_and_leaf_once(conn, monkeypatch):
    from types import SimpleNamespace
    from sentinel.feed.rolling_contract import canonical_json, digest

    conn.execute("CREATE TEMP TABLE sentinel_corpus_publications(version bigint, evidence jsonb)")
    conn.execute("CREATE TEMP TABLE sentinel_action_coverage(publication_version bigint, basis date,"
                 "through date, payload_sha256 text, payload jsonb)")
    conn.execute("CREATE TEMP TABLE sentinel_action_history(session date, publication_version bigint,"
                 "payload_sha256 text, payload jsonb)")
    expected = {}
    for version, days in ((1, ('2026-11-24', '2026-11-23')), (2, ('2026-11-25',))):
        added = {}
        for day in days:
            record = {'session': day, 'publication_version': version}
            expected[day] = record
            added[day] = digest(record)
            conn.execute("INSERT INTO sentinel_action_history VALUES (%s,%s,%s,%s)",
                         (day, version, added[day], canonical_json(record)))
        cover = dict(basis='2026-11-20', through='2026-11-27', added=added, candidate=version)
        evidence = {'action_history': digest(cover)}
        conn.execute("INSERT INTO sentinel_action_coverage VALUES (%s,%s,%s,%s,%s)",
                     (version, cover['basis'], cover['through'], digest(cover), canonical_json(cover)))
        conn.execute("INSERT INTO sentinel_corpus_publications VALUES (%s,%s)", (version, canonical_json(evidence)))
    pub = SimpleNamespace(version=2, evidence=evidence)
    calls = []
    def counted(payload):
        calls.append(payload.get('candidate') or payload['session'])
        return digest(payload)
    monkeypatch.setattr(action_history, 'digest', counted)
    def read():
        return action_history.coverage_and_records(conn, pub, start=date(2026,11,20), end=date(2026,11,27))
    actual_cover, records = read()
    assert actual_cover == cover and records == expected and list(records) == sorted(expected)
    assert sorted(calls, key=str) == sorted([1, 2, *expected], key=str)
    # Cash's first ex-date is inclusive, and an empty one-day probe outside
    # the covered interval does not require coverage until it finds a record.
    _, inclusive = action_history.coverage_and_records(conn, pub, start=date(2026,11,23),
        end=date(2026,11,24), record_start=date(2026,11,22))
    assert list(inclusive) == ['2026-11-23', '2026-11-24']
    assert action_history.coverage_and_records(conn, pub, start=date(2025,1,1),
        end=date(2025,1,2), coverage_only_if_records=True) == (None, {})
    with pytest.raises(feed_inputs.ExecutionInputsRefused):
        action_history.coverage_and_records(conn, pub, start=date(2025,1,1), end=date(2025,1,2))
    # Mutate a parent that is not the requested publication: a dated leaf match
    # cannot substitute for verifying the full historical coverage.
    conn.execute("UPDATE sentinel_action_coverage SET payload=payload || '{\"alien\":true}' WHERE publication_version=1")
    with pytest.raises(ValueError, match='COVERAGE_CORRUPT'):
        read()


def test_text_reference_publication_retirement_and_schema_restart(conn, operational_source, monkeypatch):
    monkeypatch.setattr(rolling_store, 'JSONB_EVIDENCE_BYTES', 1)
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _: False)
    first = publish(conn)
    first_ref = conn.execute('SELECT reference_sha256 FROM sentinel_price_candidates WHERE candidate_id=%s',
                             (first['candidate_id'],)).fetchone()[0]
    original = rolling_store.load_evidence(conn, first_ref)
    # A different admitted reference generation lets maintenance release the old one.
    operational_source['TICKERS'][0]['name'] = 'updated reference fixture'
    second = publish(conn, operational_source, monkeypatch)
    assert second['data_version'] == 2
    assert rolling_store.load_evidence(conn, first_ref) == original
    conn.commit()
    retention.idle_pass(conn.info.dsn)
    assert conn.execute('SELECT payload,canonical_payload FROM sentinel_snapshot_evidence '
                        'WHERE evidence_sha256=%s', (first_ref,)).fetchone() == (None, None)
    assert op.published(conn, first['job_id']) == first
    assert rolling_store.put_evidence(conn, original) == first_ref
    conn.commit()
    runtime_schema.migrate_feed_schema(conn)
    runtime_schema.require_feed_schema(conn)
    assert rolling_store.load_evidence(conn, first_ref) == original


def test_terminal_candidate_cleanup_preserves_job_and_exact_reacquisition(conn, operational_source, monkeypatch):
    from sentinel.feed.rolling_source import ArchiveSource
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _: False)
    original = ArchiveSource.corroborate
    def fail(*args):
        raise ValueError('source interrupted')
    monkeypatch.setattr(ArchiveSource, 'corroborate', fail)
    job = enqueue(conn)
    with pytest.raises(ValueError, match='source interrupted'):
        op.prepare(conn, job)
    status = jobs.status(conn, job)
    assert status['state'] == 'REFUSED'
    candidate = status['candidate_id']
    assert not rolling_store.retired(conn, candidate)
    conn.commit()
    retention.idle_pass(conn.info.dsn)
    assert rolling_store.retired(conn, candidate)
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 0
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_job_components WHERE job_id=%s', (job,)).fetchone()[0] > 0
    monkeypatch.setattr(ArchiveSource, 'corroborate', original)
    result = publish(conn)
    assert len(list(rolling_store.read_bars(conn, result['candidate_id']))) == 600
    assert jobs.status(conn, job)['state'] == 'REFUSED'


def test_active_job_and_worker_scratch_survive_maintenance(conn, operational_source, monkeypatch):
    from sentinel.feed.rolling_source import ArchiveSource
    import psycopg
    real = ArchiveSource.corroborate
    def concurrent(source):
        # Candidate is sealed but worker retains its lease during corroboration.
        with psycopg.connect(conn.info.dsn) as other:
            assert MAINTAIN(other)['status'] == 'COMPLETE'
        assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 600
        assert conn.execute('SELECT count(*) FROM sentinel_acquisition_prices').fetchone()[0] == 600
        return real(source)
    monkeypatch.setattr(ArchiveSource, 'corroborate', concurrent)
    assert publish(conn)['data_version'] == 1


def test_explicit_read_only_generation_reader_pins_until_transaction_ends(conn, operational_source, monkeypatch):
    import psycopg
    monkeypatch.setattr(retention, 'maintain', lambda *_: None)
    first = publish(conn)
    publish(conn, operational_source, monkeypatch)
    conn.commit()
    with psycopg.connect(conn.info.dsn) as reader:
        reader.execute('SET TRANSACTION READ ONLY')
        assert len(list(rolling_store.read_bars(reader, first['candidate_id']))) == 600
        assert MAINTAIN(conn)['status'] == 'RETRY'
        reader.rollback()
    assert MAINTAIN(conn)['deleted_rows'] == 900


def test_history_outside_initial_basis_is_not_fabricated(conn, operational_source):
    publish(conn)
    with pytest.raises(feed_inputs.ExecutionInputsRefused, match='HISTORY_UNAVAILABLE'):
        feed_actions.action_lookup(conn, start=date(2000, 1, 3), end=date(2026, 9, 14))


def test_backup_authority_refusal_retains_data_and_retries(conn, operational_source, monkeypatch):
    from sentinel import backup_runtime_authority
    monkeypatch.setattr(retention, 'maintain', lambda *_: None)
    first = publish(conn)
    publish(conn, operational_source, monkeypatch)
    conn.commit()
    with monkeypatch.context() as patch:
        def refuse(*args, **kwargs):
            raise RuntimeError('backup authority unavailable')
        patch.setattr(backup_runtime_authority, 'require', refuse)
        assert MAINTAIN(conn)['status'] == 'RETRY'
        assert len(list(rolling_store.read_bars(conn, first['candidate_id']))) == 600
    conn.commit()
    assert MAINTAIN(conn)['deleted_rows'] == 900


def test_retained_payload_cannot_be_rehydrated_under_different_identity(conn, operational_source, monkeypatch):
    from sentinel.feed.rolling_source import ArchiveSource
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _: False)
    def fail(*args):
        raise ValueError('source interrupted')
    monkeypatch.setattr(ArchiveSource, 'corroborate', fail)
    with pytest.raises(ValueError, match='source interrupted'):
        publish(conn)
    retention.idle_pass(conn.info.dsn)
    sha = conn.execute('SELECT evidence_sha256 FROM sentinel_snapshot_evidence WHERE payload IS NULL LIMIT 1').fetchone()[0]
    conn.commit()
    with pytest.raises(Exception, match='retirement requires'):
        conn.execute("UPDATE sentinel_snapshot_evidence SET payload='{}'::jsonb,restored_bytes='{}' WHERE evidence_sha256=%s", (sha,))
    conn.rollback()


def test_pinned_candidates_do_not_starve_retirement(conn, operational_source, monkeypatch):
    import uuid
    monkeypatch.setattr(retention, 'maintain', lambda *_: None)
    first = publish(conn)
    publish(conn, operational_source, monkeypatch)
    template = conn.execute('SELECT window_start,window_end,session_axis,reference_sha256,source_evidence_sha256,dependencies_sha256 '
                            'FROM sentinel_price_candidates WHERE candidate_id=%s', (first['candidate_id'],)).fetchone()
    from sentinel.feed.rolling_contract import canonical_json
    for index in range(1, 34):
        conn.execute('INSERT INTO sentinel_price_candidates(candidate_id,window_start,window_end,session_axis,reference_sha256,source_evidence_sha256,dependencies_sha256) '
                     'VALUES(%s,%s,%s,%s::jsonb,%s,%s,%s)',
                     (str(uuid.UUID(int=index)), template[0], template[1], canonical_json(template[2]), *template[3:]))
    conn.commit()
    assert MAINTAIN(conn)['deleted_rows'] == 900
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_retirements '
                        'WHERE candidate_id=ANY(%s::uuid[])',
                        ([str(uuid.UUID(int=index)) for index in range(1,34)],)).fetchone()[0] == 0
    conn.commit()
    assert MAINTAIN(conn)['deleted_rows'] == 0


def test_idempotent_schema_migration_after_cleanup_preserves_archive(conn, aged):
    expected = feed_actions.action_lookup(conn, start=date(2024, 12, 13), end=date(2026, 9, 14))('1')
    conn.commit()
    runtime_schema.migrate_feed_schema(conn)
    assert feed_actions.action_lookup(conn, start=date(2024, 12, 13), end=date(2026, 9, 14))('1') == expected


def test_advance_cannot_bridge_unobserved_action_interval(conn, operational_source, monkeypatch):
    aged_source(operational_source, monkeypatch, '2025-01-02')
    publish(conn)
    aged_source(operational_source, monkeypatch, '2026-09-14')
    with pytest.raises(ValueError, match='COVERAGE_GAP'):
        publish(conn)
    assert conn.execute('SELECT count(*) FROM sentinel_corpus_publications').fetchone()[0] == 1
    assert conn.execute('SELECT count(*) FROM sentinel_action_coverage').fetchone()[0] == 1


def test_retirement_requires_shared_writer_ownership(conn, operational_source, monkeypatch):
    monkeypatch.setattr(retention, 'maintain', lambda *_: None)
    first = publish(conn)
    publish(conn, operational_source, monkeypatch)
    conn.commit()
    with pytest.raises(Exception, match='retirement requires'):
        conn.execute('INSERT INTO sentinel_snapshot_retirements(candidate_id) VALUES(%s)', (first['candidate_id'],))
    conn.rollback()


def test_idle_maintenance_drains_backlog_without_another_publication(conn, operational_source, monkeypatch):
    monkeypatch.setattr(retention, 'opening_execution_due', lambda _: False)
    for _ in range(4):
        latest = publish(conn, operational_source, monkeypatch)
    conn.commit()
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 2400
    conn.rollback()
    with store.connect(conn.info.dsn) as other_worker:
        other_worker.execute('LOCK TABLE sentinel_snapshot_maintenance IN SHARE ROW EXCLUSIVE MODE')
        assert retention.idle_pass(conn.info.dsn) is False
    # A deferred pass stops work for its current wake only. Later independent
    # wakes must drain the backlog without publishing another snapshot.
    for _ in range(10):
        if conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 600:
            break
        conn.rollback()
        retention.idle_pass(conn.info.dsn)
    assert conn.execute('SELECT count(*) FROM sentinel_snapshot_bars').fetchone()[0] == 600
    assert conn.execute('SELECT count(*) FROM sentinel_corpus_publications').fetchone()[0] == 4
    assert not rolling_store.retired(conn, latest['candidate_id'])


def test_shadow_idle_loop_drains_then_yields_without_reacquisition(monkeypatch):
    from sentinel import shadow_supervisor as service
    clock, calls = [0], []
    monkeypatch.setattr(service.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(service.time, 'sleep', lambda n: clock.__setitem__(0, clock[0] + n))
    def observe(*args, **kwargs):
        calls.append(clock[0])
        return len(calls) < 2, None, 1
    monkeypatch.setattr(service.supervisor_io, 'run', observe)
    stopping = lambda: False
    service._poll_after_worker(deadline=75, close_at=None, stopping=stopping,
        heartbeat=lambda: None, idle_work=service._IdleRetention('private', stopping))
    assert calls == [0, service.RETENTION_SPACING_SECONDS] and clock[0] == 75
