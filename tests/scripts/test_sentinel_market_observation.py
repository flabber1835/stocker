"""A green sample does not erase a brief durable failure between polls."""
from copy import deepcopy

import pytest

from tools import sentinel_market_observation as monitor


def test_failed_and_recovered_between_healthy_samples_are_both_retained():
    cursor = dict(scope='a'*64, head=10)
    events = [dict(sequence=11, kind='FAILED', at='2026-12-03T21:17:32.272975+00:00'),
              dict(sequence=12, kind='RECOVERED', at='2026-12-03T21:17:42.107807+00:00')]
    review = dict(scope=cursor['scope'], head=12, events=list(reversed(events)))
    delta = monitor.review_delta(cursor, review)
    assert delta['events'] == events and delta['gaps'] == []
    assert monitor.review_delta(delta['cursor'], review)['events'] == []
    assert monitor.review_delta(cursor, None)['cursor'] == cursor
    review['head'] = 14
    assert monitor.review_delta(cursor, review)['gaps'] == [[13, 14]]
    review['events'] = [events[-1]]
    assert monitor.review_delta(cursor, review)['gaps'] == [[11, 11], [13, 14]]


@pytest.mark.parametrize('fault', ['scope', 'regression', 'repeated', 'clock', 'future_sequence'])
def test_unproved_review_continuity_is_explicit(fault):
    cursor = dict(scope='a'*64, head=10)
    event = dict(sequence=11, kind='FAILED', at='2026-12-03T21:17:32+00:00')
    review = dict(scope=cursor['scope'], head=11, events=[event])
    if fault == 'scope': review['scope'] = 'b'*64
    elif fault == 'regression': cursor['head'] = 12
    elif fault == 'repeated': review['events'].append(deepcopy(event))
    elif fault == 'clock': event['at'] = '2026-12-03T21:17:32'
    else: event['sequence'] = 12
    with pytest.raises(ValueError):
        monitor.review_delta(cursor, review)


@pytest.mark.parametrize('line,severity', [
    ('2026-12-03T21:00:00Z {"schema":"sentinel.supervisor-diagnostic/1","outcome":"BEGIN","error":null}', 'normal'),
    ('{"schema":"sentinel.supervisor-diagnostic/1","outcome":"ACCEPTED","error":null}', 'normal'),
    ('{"schema":"sentinel.supervisor-diagnostic/1","outcome":"FAILED","error":null}', 'error'),
    ('{"error":"READ_TIMEOUT"}', 'error'),
    ('{"schema":"sentinel.account-read-timeout/1","phase":"FIRST_ACCOUNT"}', 'error'),
    ('{"error":null,"level":"WARNING"}', 'warning'),
    ('{"error":null}', 'unclassified'), ('Traceback (most recent call last):', 'error'),
])
def test_structured_log_severity_uses_values(line, severity):
    assert monitor.log_severity(line) == severity
