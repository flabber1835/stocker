from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

from sentinel.panel import freshness_diagnostics as diagnostic, model


def test_noncurrent_diagnostics_preserve_original_expiry_and_coalesce(caplog, monkeypatch):
    start = datetime(2026, 11, 30, 21, 43, tzinfo=timezone.utc)
    clock = [1.0]
    monkeypatch.setattr(diagnostic.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(diagnostic, '_previous', None)
    panel = model.Panel(now=start + timedelta(seconds=12), rows=[],
                        observation_current=False, observation_retained=True,
                        observation_changed_scopes=('PAPER',))
    def report(p=panel):
        diagnostic.report(p, generated_at=start, valid_until=start+timedelta(seconds=10), head_changed=False)
    report()
    report()
    assert len(caplog.records) == 1
    payload = json.loads(caplog.records[0].getMessage().split('=', 1)[1])
    assert payload['expired'] is True and payload['changed_scopes'] == ['PAPER']
    assert payload['original_valid_until'] == (start+timedelta(seconds=10)).isoformat()
    assert payload['review_changed'] is False
    clock[0] += 30
    report()
    assert len(caplog.records) == 2
    report(replace(panel, observation_current=True))
    report()
    assert len(caplog.records) == 3
