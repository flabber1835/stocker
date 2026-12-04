"""Pure diagnostics for finite market-boundary monitors; no I/O or authority."""
from datetime import datetime
import json
import re


def log_severity(line):
    """An error field name is not an error. Preserve unknown structured logs."""
    if not isinstance(line, str) or len(line) > 64*1024:
        return 'unclassified'
    raw = line.partition(' ')[2] if re.match(r'^\d{4}-\d\d-\d\dT', line) else line
    try:
        body = json.loads(raw)
    except (ValueError, TypeError):
        return ('error' if re.search(r'\b(ERROR|Traceback|TIMEOUT|REFUSED|Exception)\b', raw, re.I)
                else 'warning' if re.search(r'\bWARNING\b', raw, re.I) else 'unclassified')
    if not isinstance(body, dict):
        return 'unclassified'
    if (body.get('error') is not None or body.get('outcome') in ('FAILED', 'REFUSED', 'TIMEOUT')
            or body.get('level') in ('ERROR', 'CRITICAL')
            or body.get('schema') == 'sentinel.account-read-timeout/1'):
        return 'error'
    if body.get('level') == 'WARNING':
        return 'warning'
    if body.get('schema') == 'sentinel.supervisor-diagnostic/1' and body.get('outcome') in ('BEGIN', 'ACCEPTED'):
        return 'normal'
    return 'unclassified'


def review_delta(cursor, review):
    """Retain brief durable incidents between samples and expose tail gaps."""
    if review is None:
        return dict(cursor=cursor, events=[], gaps=[], available=False)
    if not isinstance(review, dict):
        raise ValueError('review must be an object')
    scope, head, events = (review.get(key) for key in ('scope', 'head', 'events'))
    if (not isinstance(scope, str) or re.fullmatch('[a-f0-9]{64}', scope) is None
            or type(head) is not int or head < 0 or not isinstance(events, list) or len(events) > 20):
        raise ValueError('review scope, head or bounded event tail malformed')
    if cursor is not None and not isinstance(cursor, dict):
        raise ValueError('review cursor must be an object')
    previous = head if cursor is None else cursor.get('head')
    if cursor is not None and (set(cursor) != {'scope', 'head'} or cursor['scope'] != scope
            or type(previous) is not int or not 0 <= previous <= head):
        raise ValueError('review scope changed or head regressed')
    ordered = []
    for event in events:
        if (not isinstance(event, dict) or type(event.get('sequence')) is not int
                or not 0 < event['sequence'] <= head
                or event.get('kind') not in ('STARTED', 'FAILED', 'RECOVERED', 'REVIEW', 'ACKNOWLEDGED')
                or not isinstance(event.get('at'), str)):
            raise ValueError('review event malformed')
        stamp = datetime.fromisoformat(event['at'])
        if stamp.utcoffset() is None:
            raise ValueError('review event clock must be aware')
        if event['sequence'] > previous:
            ordered.append(event)
    ordered.sort(key=lambda event: event['sequence'])
    sequences = [event['sequence'] for event in events]
    if len(set(sequences)) != len(sequences):
        raise ValueError('review event sequence repeated')
    gaps, expected = [], previous+1
    for event in ordered:
        if expected < event['sequence']:
            gaps.append([expected, event['sequence']-1])
        expected = event['sequence']+1
    if expected <= head:
        gaps.append([expected, head])
    return dict(cursor=dict(scope=scope, head=head), events=ordered, gaps=gaps, available=True)
