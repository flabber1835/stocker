"""Fenced complete parts; their presence never grants publication authority."""
from __future__ import annotations

import json
import hashlib
from itertools import islice
from contextlib import contextmanager

from sentinel.feed import authority, compact_prices, progress, provider_budget, rolling_jobs as jobs, store
from sentinel.feed.rolling_contract import canonical_json, digest
from sentinel.feed.tickers_authority import _Fingerprint

LEGACY_SCHEMA = "sentinel.acquisition-part/1"
SCHEMA = "sentinel.acquisition-part/2"
MAX_SUCCESSORS = 3
JSONB_REFERENCE_BYTES = 1024 * 1024
MAX_REFERENCE_BYTES = 256 * 1024 * 1024


class SourceRevision(jobs.JobRefused, authority.VendorPublicationUnstable):
    def __init__(self, component, before, after):
        if component != "*" and not jobs._COMPONENT.fullmatch(component):
            raise ValueError("invalid source component")
        self.component = component
        super().__init__(f"source component {component} changed generation or content; previous={before}; current={after}")


class PartCorrupt(RuntimeError):
    pass


class SourceRecoveryExhausted(jobs.JobRefused):
    pass


def fingerprint(rows):
    result = _Fingerprint()
    for row in rows:
        result.add(canonical_json(row).encode("ascii"))
    return result.digest()


class Parts:
    def __init__(self, conn, lease):
        self.conn, self.lease = conn, lease

    @contextmanager
    def unit(self):
        jobs.heartbeat(self.conn, self.lease, lease_seconds=600)
        remaining = jobs.status(self.conn, self.lease.job_id)["remaining_seconds"]
        self.conn.commit()
        with provider_budget.budget(seconds=min(500, remaining)):
            yield

    def _manifest(self, part_id, *, expected_generation=None, defer_prices=False, commit_progress=True):
        row = self.conn.execute("SELECT manifest,reference_payload,canonical_reference FROM sentinel_acquisition_parts "
                                "WHERE part_id=%s", (part_id,)).fetchone()
        if row is None:
            return None
        manifest, payload, encoded = row
        if digest(manifest) != part_id or manifest.get("schema") not in (LEGACY_SCHEMA, SCHEMA, compact_prices.SCHEMA):
            raise PartCorrupt("retained acquisition manifest checksum mismatch: " + part_id)
        # A mismatched generation cannot be selected. Do not replay obsolete
        # payload merely to discover that its manifest already rules out reuse.
        if expected_generation is not None and manifest["generation"] != expected_generation:
            return manifest, None
        if manifest["schema"] == compact_prices.SCHEMA:
            if payload is not None:
                raise PartCorrupt('ambiguous compact price reference: ' + part_id)
            data = compact_prices.document(part_id, manifest, encoded)
            if not defer_prices:
                for _ in compact_prices.rows(part_id, manifest, data):
                    pass
            return manifest, data['auxiliary']
        if encoded is not None:
            from sentinel.feed.acquisition_limits import check
            check('ACQUISITION_REFERENCE_BYTES', len(encoded), MAX_REFERENCE_BYTES)
            expected_reference = (manifest['reference_sha256'] if manifest['schema'] == SCHEMA
                                  else manifest['content_sha256'])
            if payload is not None or hashlib.sha256(encoded.encode('utf-8')).hexdigest() != expected_reference:
                raise PartCorrupt('retained acquisition reference bytes changed: ' + part_id)
            try:
                payload = json.loads(encoded)
            except (ValueError, TypeError) as exc:
                raise PartCorrupt('retained acquisition reference JSON invalid: ' + part_id) from exc
        if manifest['schema'] == SCHEMA and manifest.get('reference_sha256') != (
                digest(payload) if payload is not None else None):
            raise PartCorrupt('retained acquisition auxiliary payload checksum mismatch: ' + part_id)
        if manifest["component"].startswith("SEP.") and defer_prices:
            return manifest, payload
        if manifest["component"].startswith("SEP."):
            payload_part = self.conn.execute('SELECT payload_part_id FROM sentinel_acquisition_price_links WHERE part_id=%s', (part_id,)).fetchone()
            payload_id = payload_part[0] if payload_part else part_id
            observed = _Fingerprint()
            with store.streaming_cursor(self.conn,
                    "SELECT payload,session,ticker FROM sentinel_acquisition_prices WHERE part_id=%s "
                    'ORDER BY session,ticker COLLATE "C"', (payload_id,), batch=5000, withhold=True) as cur:
                for index, (encoded, day, ticker) in enumerate(cur, 1):
                    row = json.loads(encoded)
                    if row["date"] != str(day) or row["ticker"] != ticker:
                        raise PartCorrupt("retained acquisition price key mismatch: " + part_id)
                    observed.add(canonical_json(row).encode("ascii"))
                    if index % 5000 == 0:
                        jobs.heartbeat(self.conn, self.lease, lease_seconds=600)
                        if commit_progress:
                            self.conn.commit()
            valid = observed.rows == manifest["rows"] and observed.digest() == manifest["content_sha256"]
        else:
            valid = payload is not None and digest(payload) == manifest["content_sha256"]
        if not valid:
            raise PartCorrupt("retained acquisition payload checksum mismatch: " + part_id)
        return manifest, payload

    def get(self, component, generation, *, defer_prices=False):
        jobs._owned(self.conn, self.lease)
        job = self.lease.job_id
        for depth in range(MAX_SUCCESSORS + 1):
            binding = self.conn.execute("SELECT part_id FROM sentinel_acquisition_bindings "
                "WHERE job_id=%s AND component=%s", (job, component)).fetchone()
            if binding:
                value = self._manifest(binding[0], expected_generation=generation,
                                       defer_prices=defer_prices)
                if value:
                    manifest, payload = value
                    if manifest["component"] != component:
                        raise PartCorrupt("retained acquisition binding differs from component")
                    if manifest["generation"] == generation:
                        self._bind(component, binding[0])
                        self.conn.commit()
                        return manifest, payload
                    if depth == 0:
                        raise SourceRevision(component, digest(manifest["generation"]), digest(generation))
            parent = self.conn.execute("SELECT parent_job_id,excluded_component FROM "
                "sentinel_acquisition_successors WHERE child_job_id=%s", (job,)).fetchone()
            if not parent or parent[1] in (component, "*"):
                break
            job = str(parent[0])
        self.conn.commit()
        return None

    def _bind(self, component, part_id):
        jobs._owned(self.conn, self.lease)
        self.conn.execute("INSERT INTO sentinel_acquisition_bindings VALUES(%s,%s,%s) "
                          "ON CONFLICT DO NOTHING", (self.lease.job_id, component, part_id))
        actual = self.conn.execute("SELECT part_id FROM sentinel_acquisition_bindings "
            "WHERE job_id=%s AND component=%s", (self.lease.job_id, component)).fetchone()
        if actual != (part_id,):
            raise PartCorrupt("acquisition binding is immutable: " + component)

    def put(self, component, generation, *, payload=None, prices=None, evidence=None, rows=0):
        jobs._owned(self.conn, self.lease)
        encoded = canonical_json(payload) if payload is not None else None
        if encoded is not None:
            from sentinel.feed.acquisition_limits import check
            check('ACQUISITION_REFERENCE_BYTES', len(encoded), MAX_REFERENCE_BYTES)
        packed = None
        if (component.startswith('SEP.') and generation.get('provider') == 'ALPACA_OPENFIGI'
                and isinstance(prices, list) and len(prices) == rows
                and compact_prices.MIN_ROWS <= rows <= compact_prices.MAX_ROWS):
            packed = compact_prices.pack(prices, payload, component)
        content = (packed[1] if packed else fingerprint(prices) if prices is not None else
                   hashlib.sha256(encoded.encode('ascii')).hexdigest() if encoded is not None else digest(None))
        manifest = dict(schema=SCHEMA, job_id=self.lease.job_id, component=component, generation=generation,
                        content_sha256=content, reference_sha256=digest(payload) if payload is not None else None,
                        rows=rows, evidence=evidence)
        if packed:
            encoded, _ = packed
            manifest.update(schema=compact_prices.SCHEMA,
                            reference_sha256=hashlib.sha256(encoded.encode('ascii')).hexdigest())
        part_id = digest(manifest)
        large = packed is not None or (encoded is not None and len(encoded) > JSONB_REFERENCE_BYTES)
        inserted = self.conn.execute("INSERT INTO sentinel_acquisition_parts(part_id,manifest,reference_payload,canonical_reference) "
            "VALUES(%s,%s::jsonb,%s::jsonb,%s) ON CONFLICT DO NOTHING RETURNING part_id",
            (part_id, canonical_json(manifest), None if large else encoded, encoded if large else None)).fetchone()
        shared = None
        if inserted and prices is not None and not packed:
            from sentinel.feed import rolling_store
            rolling_store._pin_reader(self.conn)
            # Keep the small metadata shortlist ahead of price existence. A
            # pulled-up EXISTS can otherwise enumerate every retained price.
            shared = self.conn.execute("WITH candidate_parts AS MATERIALIZED ("
                "SELECT a.part_id,a.created_at,a.manifest FROM sentinel_acquisition_parts a "
                "WHERE a.manifest->>'component'=%s AND a.manifest->>'content_sha256'=%s "
                "AND a.manifest->>'rows'=%s AND a.part_id<>%s "
                "AND NOT EXISTS(SELECT 1 FROM sentinel_acquisition_price_links l WHERE l.part_id=a.part_id)) "
                "SELECT a.part_id FROM candidate_parts a "
                "WHERE (SELECT true FROM sentinel_acquisition_prices p WHERE p.part_id=a.part_id LIMIT 1) IS TRUE "
                "AND (sentinel_acquisition_part_pinned(a.part_id) OR "
                "(SELECT count(*) FROM sentinel_acquisition_prices p WHERE p.part_id=a.part_id)="
                "(a.manifest->>'rows')::bigint) "
                "ORDER BY a.created_at LIMIT 1", (component, content, str(rows), part_id)).fetchone()
            if shared:
                self._manifest(shared[0], commit_progress=False)
                self.conn.execute('INSERT INTO sentinel_acquisition_price_links VALUES(%s,%s)', (part_id, shared[0]))
        if inserted and prices is not None and not shared and not packed:
            iterator = iter(prices)
            with self.conn.cursor() as cur:
                while batch := list(islice(iterator, 5000)):
                    with cur.copy("COPY sentinel_acquisition_prices(part_id,session,ticker,payload) FROM STDIN") as copy:
                        for row in batch:
                            copy.write_row((part_id, row["date"], row["ticker"], canonical_json(row)))
                    jobs.heartbeat(self.conn, self.lease, lease_seconds=600)
        if not inserted:
            self._manifest(part_id)  # A matching name never suffices for reuse.
        self._bind(component, part_id)  # Recheck fence and server time after writes.
        self.conn.commit()
        return manifest, payload


class PricePartVerifier:
    """Verify complete retained SEP payloads during an otherwise required scan."""

    def __init__(self, manifests):
        self.expected = dict(manifests)
        self.observed = {part_id: _Fingerprint() for part_id in self.expected}

    def add(self, part_id, encoded, day, ticker):
        if part_id not in self.expected:
            raise PartCorrupt("unbound retained acquisition price part")
        row = json.loads(encoded)
        if row["date"] != str(day) or row["ticker"] != ticker:
            raise PartCorrupt("retained acquisition price key mismatch: " + part_id)
        self.observed[part_id].add(canonical_json(row).encode("ascii"))
        return row

    def finish(self):
        for part_id, manifest in self.expected.items():
            observed = self.observed[part_id]
            if (observed.rows != manifest["rows"]
                    or observed.digest() != manifest["content_sha256"]):
                raise PartCorrupt("retained acquisition payload checksum mismatch: " + part_id)


def price_rows(conn, job_id, *, tickers=None, verifier=None):
    """Project only SEP equity domains in canonical global session order."""
    from sentinel.feed.staging_impl import _source_or_compat
    packed = conn.execute("SELECT 1 FROM sentinel_acquisition_bindings b "
        "JOIN sentinel_acquisition_parts a USING(part_id) WHERE b.job_id=%s "
        "AND b.component LIKE 'SEP.%%' AND a.manifest->>'schema'=%s LIMIT 1",
        (job_id, compact_prices.SCHEMA)).fetchone()
    if packed:
        from contextlib import closing
        from sentinel.feed.rolling_builder import bound_price_rows
        with closing(bound_price_rows(conn, job_id, verifier=verifier)) as stream:
            for row in stream:
                if tickers is None or row['ticker'] in tickers:
                    yield {'date': row['date'], 'ticker': row['ticker'], **{
                        field: _source_or_compat(row.get(field), row.get(field))
                        for field in ('open', 'close', 'closeunadj', 'volume')}}
        return
    query = ("SELECT b.part_id,p.session,p.ticker,p.payload FROM sentinel_acquisition_bindings b "
             "LEFT JOIN sentinel_acquisition_price_links l USING(part_id) "
             "JOIN sentinel_acquisition_prices p ON p.part_id=COALESCE(l.payload_part_id,b.part_id) "
             "WHERE b.job_id=%s AND b.component LIKE 'SEP.%%' ")
    params = (job_id,)
    if tickers is not None:
        if not tickers:
            return
        query += "AND p.ticker = ANY(%s) "
        params += (list(tickers),)
    query += 'ORDER BY p.session,p.ticker COLLATE "C"'
    with store.streaming_cursor(conn, query, params, batch=5000, withhold=True) as cur:
        previous = None
        for part_id, day, ticker, encoded in cur:
            row = verifier.add(part_id, encoded, day, ticker) if verifier else json.loads(encoded)
            key = (row["date"], row["ticker"])
            if key == previous:
                raise PartCorrupt("duplicate price key across retained acquisition parts")
            previous = key
            yield {"date": row["date"], "ticker": row["ticker"], **{
                field: _source_or_compat(row.get(field), row.get(field))
                for field in ("open", "close", "closeunadj", "volume")}}
    if verifier:
        verifier.finish()


def successor(conn, job_id, component):
    """Only typed revisions enter here. Preserve one absolute deadline and request."""
    current = jobs.status(conn, job_id)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (int(current["request_sha256"][:15], 16),))
    current = jobs.status(conn, job_id)
    existing = conn.execute("SELECT child_job_id FROM sentinel_acquisition_successors "
                            "WHERE parent_job_id=%s", (job_id,)).fetchone()
    if existing:
        conn.commit()
        return str(existing[0])
    if current["state"] != "REFUSED" or current["reason"] != "SOURCE_GENERATION_CHANGED":
        raise jobs.JobRefused("source successor requires a recorded source-revision refusal")
    ancestor, depth = job_id, 0
    while parent := conn.execute("SELECT parent_job_id FROM sentinel_acquisition_successors "
                                "WHERE child_job_id=%s", (ancestor,)).fetchone():
        ancestor, depth = str(parent[0]), depth + 1
    if depth >= MAX_SUCCESSORS or current["remaining_seconds"] <= 1:
        raise SourceRecoveryExhausted("source revision restart limit or original deadline exhausted; "
            f"component={component}; successors={depth}/{MAX_SUCCESSORS}; "
            f"remaining_seconds={int(current['remaining_seconds'])}")
    # Serialize with retirement while a successor acquires dependency pins.
    conn.execute("LOCK TABLE sentinel_acquisition_parts IN SHARE MODE")
    child = jobs.enqueue(conn, jobs.PreparationRequest.model_validate(current["request"]),
                         budget_seconds=1, absolute_deadline=current["deadline"])
    child_state = jobs.status(conn, child)
    if child_state["deadline"] != current["deadline"]:
        raise jobs.JobRefused("successor cannot adopt a different deadline")
    conn.execute("INSERT INTO sentinel_acquisition_successors VALUES(%s,%s,%s)",
                 (job_id, child, component))
    if conn.execute("SELECT 1 FROM sentinel_operational_snapshot_jobs WHERE job_id=%s", (job_id,)).fetchone():
        conn.execute("INSERT INTO sentinel_operational_snapshot_jobs VALUES(%s) ON CONFLICT DO NOTHING", (child,))
    conn.commit()
    details = {}
    if component != "*":
        details["table"] = component.split(".")[0]
        if component.startswith(('TICKERS.ASSETS','TICKERS.PLAN','TICKERS.FIGI.')):
            details['component'] = component
        elif "." in component:
            _, lo, hi = component.split(".")
            details.update(date_from=lo, date_to=hi)
    progress.emit("source_replay", "selected", reason="SOURCE_REVISION_RESTART", **details,
                  part=depth + 1, parts=MAX_SUCCESSORS,
                  remaining_seconds=int(current["remaining_seconds"]))
    return child
