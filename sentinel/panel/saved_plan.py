"""One committed display of the uniquely eligible, originally sized PAPER plan."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os

import psycopg
from psycopg.types.json import Jsonb

from sentinel.panel import intent_memo, operational_schema, review_store
from sentinel.paper_plan_preview import PlanPreview, dated_ticker_rows

SCOPE = 'DISPLAY:SAVED_PLAN'
SCHEMA = 'sentinel.saved-paper-plan/1'
_collection = ContextVar('saved_plan_collection', default=None)


@contextmanager
def collecting():
    changes = []
    token = _collection.set(changes)
    try:
        yield changes
    finally:
        _collection.reset(token)


def _paper_snapshot(conn, expected_broker):
    return (expected_broker == 'alpaca' and isinstance(conn, psycopg.Connection)
            and conn.read_only is True and conn.isolation_level == psycopg.IsolationLevel.REPEATABLE_READ)


def read(conn, *, authority_loader, expected_broker):
    from sentinel import paper_plan_preview
    changes = _collection.get()
    options = {}
    if changes is not None and _paper_snapshot(conn, expected_broker):
        options['display_model'] = _Projection(changes)
    return paper_plan_preview.read(conn, authority_loader=authority_loader, expected_broker=expected_broker, **options)


def read_published(conn, *, expected_broker='alpaca'):
    """Cold dashboard fallback. A miss omits the plan without rebuilding it."""
    from sentinel import paper_plan_preview
    if not _paper_snapshot(conn, expected_broker):
        return None
    try:
        with conn.transaction():
            return paper_plan_preview.read(conn, expected_broker=expected_broker, display_model=_Projection(None))
    except (psycopg.Error, TypeError, ValueError, KeyError):
        return None


class _Projection:
    def __init__(self, changes):
        self.changes = changes
        self.subject = None

    @property
    def published_only(self):
        return self.changes is None

    def lookup(self, conn, plan, binding):
        try:
            with conn.transaction():
                version = intent_memo.row_version(conn, plan['plan_id'])
                if not intent_memo._reusable(version):
                    return None
                values = [binding, {k:v for k,v in plan.items() if k != 'now'},
                          version, os.environ.get('SENTINEL_GIT_COMMIT'), os.environ.get('SENTINEL_RUNTIME_IMAGE_DIGEST')]
                identity = json.dumps(values, sort_keys=True, separators=(',', ':'), default=str, allow_nan=False)
                self.subject = hashlib.sha256(identity.encode()).hexdigest()
                row = conn.execute(f'SELECT envelope,signature FROM {operational_schema.RECEIPTS} '
                    'WHERE scope=%s AND subject_sha256=%s AND valid_until=%s AND valid_until>clock_timestamp()',
                    (SCOPE,self.subject,plan['execute_at'])).fetchone()
                if row is None:
                    return None
                value, signed = row
                review_store.authenticate(value, signed, purpose=SCHEMA)
                if (isinstance(value,dict) and value.get('subject') == self.subject
                        and value.get('schema') == SCHEMA):
                    with conn.cursor() as cur:
                        labels = dated_ticker_rows(cur, plan['decision_session'], value['security_ids'])
                    if sorted([sid, ticker] for sid, ticker in labels) != value['labels']:
                        return None
                    preview = PlanPreview.model_validate(value['plan'])
                    if ((preview.cycle_id,preview.plan_id,preview.execute_at) ==
                            (plan['cycle_id'],plan['plan_id'],plan['execute_at'])):
                        return preview
        except (psycopg.Error, ValueError, TypeError, KeyError):
            pass  # The canonical reader establishes the plan independently.
        return None

    def remember(self, preview, identities, labels):
        if self.subject is not None:
            self.changes[:] = [(self.subject, preview, identities, sorted([sid, ticker] for sid, ticker in labels))]


def publish(conn, changes):
    """The caller owns the composition publication fence and outer transaction."""
    if not changes:
        return
    subject, preview, identities, labels = changes[0]
    value = dict(schema=SCHEMA, subject=subject, plan=preview.model_dump(mode='json'),
                 security_ids=identities, labels=labels)
    try:
        signature = review_store.signature(value, purpose=SCHEMA)
        with conn.transaction():
            conn.execute(f'INSERT INTO {operational_schema.RECEIPTS} '
                '(scope,subject_sha256,observed_at,valid_until,envelope,signature) '
                'SELECT %s,%s,%s,%s,%s,%s WHERE %s>clock_timestamp() '
                'ON CONFLICT (scope) DO UPDATE SET subject_sha256=EXCLUDED.subject_sha256,'
                'observed_at=EXCLUDED.observed_at,valid_until=EXCLUDED.valid_until,'
                'envelope=EXCLUDED.envelope,signature=EXCLUDED.signature '
                f'WHERE ({operational_schema.RECEIPTS}.subject_sha256,{operational_schema.RECEIPTS}.signature,'
                f'{operational_schema.RECEIPTS}.envelope,{operational_schema.RECEIPTS}.valid_until) IS DISTINCT FROM '
                '(EXCLUDED.subject_sha256,EXCLUDED.signature,EXCLUDED.envelope,EXCLUDED.valid_until)',
                (SCOPE,subject,preview.created_at,preview.execute_at,Jsonb(value),signature,preview.execute_at))
    except (psycopg.Error, review_store.ReviewRefused):
        return  # A subsequent owner-fenced collection can repair optional display data.
