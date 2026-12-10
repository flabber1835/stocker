"""Exercise the verifier-only byte scrub through ordinary published readiness."""
from datetime import datetime, timedelta, timezone

import pytest
from psycopg import sql

from sentinel.feed import rolling_go_inputs, rolling_store, shadow_readiness_memo, store
from sentinel.panel import price_scrub
from tests.sentinel.test_publication_read_cost import _substitute_block, alpaca_path, conn, pg, published


def test_periodic_scrub_and_invalidation(conn, published, monkeypatch):
    clock = [100., 1000.]
    monkeypatch.setattr(shadow_readiness_memo, '_clock', lambda: tuple(clock))
    memo = price_scrub.VerifierReadinessMemo()
    scans, scrubs = [], []
    original_scan = rolling_store._verify_content_uncached
    original_scrub = price_scrub._blocks_match

    def scan(*args):
        scans.append(1)
        return original_scan(*args)

    def scrub(*args):
        scrubs.append(1)
        return original_scrub(*args)

    monkeypatch.setattr(rolling_store, '_verify_content_uncached', scan)
    monkeypatch.setattr(price_scrub, '_blocks_match', scrub)

    def read(owner=memo):
        token = shadow_readiness_memo.current_memo.set(owner)
        try:
            with store.connect(conn.info.dsn) as reader:
                reader.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                result = rolling_go_inputs.readiness(reader)
                assert result.ready
                return result.checks
        finally:
            shadow_readiness_memo.current_memo.reset(token)

    initial = read()
    assert read() == initial and (len(scans), len(scrubs)) == (1, 1)
    for expected in (2, 3):
        clock[1] += shadow_readiness_memo.SCRUB_SECONDS
        assert read() == initial and (len(scans), len(scrubs)) == (1, expected)
    clock[1] += shadow_readiness_memo.SCRUB_SECONDS
    assert read() == initial and (len(scans), len(scrubs)) == (2, 4)

    # A byte check failure must execute the original reader.
    clock[0] += shadow_readiness_memo.SCRUB_SECONDS
    monkeypatch.setattr(price_scrub, '_blocks_match', lambda *_: False)
    assert read() == initial and len(scans) == 3
    monkeypatch.setattr(price_scrub, '_blocks_match', scrub)
    memo.price_slot[4] ^= 1
    clock[0] += shadow_readiness_memo.SCRUB_SECONDS
    assert read() == initial and len(scans) == 4
    assert read(price_scrub.VerifierReadinessMemo()) == initial and len(scans) == 5
    assert read(None) == initial and len(scans) == 6

    with store.connect(conn.info.dsn) as writer:
        writer.autocommit = True
        writer.execute('VACUUM FULL sentinel_normalized_blocks')
    assert read() == initial and len(scans) == 7
    _substitute_block(conn, published['candidate_id'])
    with pytest.raises(rolling_store.SnapshotStorageRefused, match='content differs'):
        read()
    assert len(scans) == 8


def test_closed_market_scrub_reuse_keeps_original_boundaries(monkeypatch):
    from sentinel import local_paper

    monkeypatch.setattr(local_paper, 'enabled', lambda: True)
    def clock(instant):
        stamp = datetime.fromisoformat(instant).astimezone(timezone.utc).timestamp()
        return stamp, stamp

    scrubbed = clock('2026-12-10T05:00:00+00:00')
    assert price_scrub._may_reuse_scrub(scrubbed, clock('2026-12-10T05:20:00+00:00'))
    assert not price_scrub._may_reuse_scrub(scrubbed, clock('2026-12-10T05:30:00+00:00'))
    assert not price_scrub._may_reuse_scrub(scrubbed, clock('2026-12-10T04:59:59+00:00'))
    prior = clock('2026-12-10T14:15:00+00:00')
    assert price_scrub._may_reuse_scrub(prior, clock('2026-12-10T14:19:00+00:00'))
    assert not price_scrub._may_reuse_scrub(prior, clock('2026-12-10T14:20:00+00:00'))


def test_scrub_reads_the_actual_bytes_and_all_sessions(conn, published, monkeypatch):
    candidate = published['candidate_id']
    days = rolling_store.manifest(conn, candidate).window.sessions
    assert price_scrub._blocks_match(conn, candidate, days)
    assert not price_scrub._blocks_match(conn, candidate, [days[0] - timedelta(days=90), *days])
    with monkeypatch.context() as patch:
        patch.setattr(price_scrub, '_blocks_match', lambda c, *_: c.execute('SELECT 1/0'))
        assert not price_scrub._scrub(conn, candidate, days)
        assert conn.execute('SELECT 1').fetchone() == (1,)
    # Simulate damaged physical bytes in the disposable database. Whitespace
    # retains identical logical JSON and the complete set of linked digests.
    constraint, = conn.execute("""SELECT conname FROM pg_constraint
        WHERE conrelid='public.sentinel_normalized_blocks'::regclass
          AND pg_get_constraintdef(oid) LIKE '%sha256(convert_to(canonical_payload%'""").fetchone()
    conn.execute(sql.SQL('ALTER TABLE public.sentinel_normalized_blocks DROP CONSTRAINT {}').format(
        sql.Identifier(constraint)))
    conn.execute('SET LOCAL session_replication_role=replica')
    conn.execute("""UPDATE public.sentinel_normalized_blocks SET canonical_payload=canonical_payload || ' '
        WHERE block_sha256=(SELECT block_sha256 FROM public.sentinel_candidate_blocks
            WHERE candidate_id=%s AND kind='BENCHMARKS' AND session=%s)""", (candidate, days[-1]))
    assert not price_scrub._blocks_match(conn, candidate, days)
