"""Byte-for-byte remeasurement of a previously decoded verifier price window."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from multiprocessing import get_context

import psycopg

from sentinel import receipt_authentication
from sentinel.feed import shadow_readiness_memo

SLOT_BYTES = 2 * 1024 * 1024
MAX_REFERENCE_PAIRS = 12_000
DECODE_SECONDS = 3600
SCRUB_REUSE_SECONDS = 1800


def _time_until_open(now):
    from sentinel import local_paper
    from sentinel.feed import calendar

    if not local_paper.enabled():
        return None
    try:
        instant = datetime.fromtimestamp(now[1], timezone.utc)
        session = calendar.next_session(calendar.latest_closed_session(instant))
        opened, _ = calendar.session_window(session)
    except (calendar.CalendarUnavailable, calendar.NonSessionDate, ValueError, OverflowError):
        return None
    return opened - instant


def _may_reuse_scrub(scrubbed, now):
    if not all(0 <= end - start < SCRUB_REUSE_SECONDS for start, end in zip(scrubbed, now, strict=True)):
        return False
    until_open = _time_until_open(now)
    return until_open is not None and until_open > timedelta(minutes=10)


def _blocks_match(conn, candidate, sessions):
    """Hash stored bytes inside PostgreSQL, at most eight session pairs per query."""
    from sentinel.feed.normalized_layout import MAX_SESSION_BYTES

    if not 1 <= len(sessions) <= 426:
        return False
    for index in range(0, len(sessions), 8):
        days = sessions[index:index + 8]
        rows = conn.execute("""
            SELECT r.session,r.kind,
                   CASE WHEN octet_length(b.canonical_payload) <= %s THEN
                       encode(sha256(convert_to(b.canonical_payload,'UTF8')),'hex') = r.block_sha256
                   END
            FROM public.sentinel_candidate_blocks r
            JOIN public.sentinel_normalized_blocks b USING(block_sha256)
            WHERE r.candidate_id=%s AND r.session=ANY(%s)
        """, (MAX_SESSION_BYTES, candidate, list(days))).fetchall()
        expected = {(day, kind) for day in days for kind in ('BARS', 'BENCHMARKS')}
        if len(rows) != len(expected) or {(day, kind) for day, kind, ok in rows if ok is True} != expected:
            return False
    return True


def _scrub(conn, candidate, sessions):
    try:
        with conn.transaction():
            return _blocks_match(conn, candidate, sessions)
    except psycopg.Error:
        # Restore the caller's snapshot before taking its ordinary canonical path.
        return False


class VerifierReadinessMemo(shadow_readiness_memo.ReadinessMemo):
    def __init__(self):
        super().__init__()
        try:
            self.price_slot = get_context('spawn').RawArray('B', SLOT_BYTES)
        except (MemoryError, OSError):
            self.price_slot = None

    def _tag(self, raw):
        return receipt_authentication.sign(dict(purpose='sentinel.verifier-price-scrub/1',
            owner=self.owner, sha256=hashlib.sha256(raw).hexdigest())).encode('ascii')

    def _save_prices(self, subject, started, scrubbed, facts):
        if (facts is None or len(facts.reference_uses) > MAX_REFERENCE_PAIRS
                or any(len(sid) > 256 or len(ticker) > 256 for sid, ticker in facts.reference_uses)):
            return
        body = [subject, started, scrubbed, facts.candidate_id, facts.snapshot_id, facts.counts, facts.positive,
                [row.model_dump(mode='json') for row in facts.benchmarks],
                [[sid, ticker, mask] for (sid, ticker), mask in facts.reference_uses.items()]]
        raw = json.dumps(body, separators=(',', ':'), allow_nan=False).encode('ascii')
        if len(raw) > SLOT_BYTES - 68:
            return
        try:
            tag = self._tag(raw)
        except receipt_authentication.ReceiptKeyUnavailable:
            return
        view = memoryview(self.price_slot).cast('B')
        view[:4] = bytes(4)
        view[4:68] = tag
        view[68:68 + len(raw)] = raw
        view[:4] = len(raw).to_bytes(4, 'big')

    def _prices(self, subject, candidate, manifest, now):
        from sentinel.feed import rolling_store

        view = memoryview(self.price_slot).cast('B')
        size = int.from_bytes(view[:4], 'big')
        if not 0 < size <= SLOT_BYTES - 68:
            return None
        tag, raw = bytes(view[4:68]), bytes(view[68:68 + size])
        try:
            valid = hmac.compare_digest(self._tag(raw), tag)
        except receipt_authentication.ReceiptKeyUnavailable:
            return None
        if not valid:
            return None
        identity, started, scrubbed, source, snapshot, counts, positive, benchmarks, uses = json.loads(raw)
        if (identity != subject or source != candidate or snapshot != manifest.snapshot_id
                or not all(0 <= end - start < DECODE_SECONDS for start, end in zip(started, now, strict=True))):
            return None
        facts = rolling_store.SnapshotReadiness(candidate, snapshot, manifest.window.sessions,
            tuple(counts), tuple(map(tuple, positive)),
            tuple(rolling_store.CanonicalBenchmark.model_validate(row) for row in benchmarks),
            {(sid, ticker): mask for sid, ticker, mask in uses})
        return started, scrubbed, facts

    def measure(self, conn, pub, load):
        if self.price_slot is None:
            return super().measure(conn, pub, load)
        until_open = _time_until_open(shadow_readiness_memo._clock())
        if until_open is not None and timedelta(0) <= until_open <= timedelta(minutes=10):
            return self._measure_prices(conn, pub, load)
        return super().measure(conn, pub, lambda: self._measure_prices(conn, pub, load))

    def _measure_prices(self, conn, pub, load):
        from sentinel.feed import publication, readiness_scope, rolling_go_inputs, rolling_store

        started = shadow_readiness_memo._clock()
        snapshot = rolling_go_inputs._assessment_snapshot(conn, pub)
        if snapshot is None:
            return load()
        binding = pub.evidence['rolling_snapshot']
        candidate = binding['candidate_id']
        pin = readiness_scope.capture(conn)
        if (candidate, binding['snapshot_id']) in pin.verified_snapshots:
            return load()
        try:
            with conn.transaction():
                subject = shadow_readiness_memo._witness(conn, pub, financial_pin=True)
                if subject is not None:
                    settings = conn.execute("SELECT current_setting('DateStyle'), "
                        "current_setting('extra_float_digits'), current_setting('client_encoding')").fetchone()
                    subject = [subject, *settings]
        except psycopg.Error:
            subject = None
        if subject is None:
            return load()
        manifest = rolling_store.manifest(conn, candidate)
        if manifest.snapshot_id != binding['snapshot_id']:
            return load()
        prior = self._prices(subject, candidate, manifest, started)
        if prior is not None:
            decoded_at, last_scrub, facts = prior
            scrubbed = not _may_reuse_scrub(last_scrub, started)
            if scrubbed and not _scrub(conn, candidate, manifest.window.sessions):
                return load()
            finished = shadow_readiness_memo._clock()
            if not all(origin <= begin <= end < origin + DECODE_SECONDS
                       for origin, begin, end in zip(decoded_at, started, finished, strict=True)):
                return load()
            readiness_scope.require_owned_publication(conn, pub)
            if rolling_go_inputs._assessment_snapshot(conn, pub) != snapshot:
                raise publication.CorpusIncoherent('PRICE_SCRUB_SNAPSHOT_CHANGED')
            readiness_scope.verified_snapshot(conn, candidate, lambda: rolling_store.VerifiedSnapshot(manifest, facts))
            if scrubbed:
                self._save_prices(subject, decoded_at, finished, facts)
            return load()

        result = load()
        # Only a completed full canonical traversal in this very pin can prime the slot.
        facts = rolling_store.readiness_facts(conn, candidate)
        if (facts is not None and len(facts.reference_uses) <= MAX_REFERENCE_PAIRS
                and _scrub(conn, candidate, manifest.window.sessions)
                and rolling_go_inputs._assessment_snapshot(conn, pub) == snapshot):
            self._save_prices(subject, started, shadow_readiness_memo._clock(), facts)
        return result
