"""Advance a synthetic rolling source to a genuinely later final session."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone

from sentinel.feed import calendar, operational_snapshot
from sentinel.feed.rolling_contract import PriceWindow


def advance_source(data, monkeypatch):
    previous = max(row['date'] for row in data['SEP'])
    session = calendar.next_session(previous)
    refreshed = datetime.fromisoformat(session).replace(tzinfo=timezone.utc) + timedelta(days=1)
    assert refreshed.date() > date.fromisoformat(session)
    data['refreshed'] = refreshed
    for table in ('SEP', 'SFP'):
        rows = [deepcopy(row) for row in data[table] if row['date'] == previous]
        for row in rows:
            row['date'] = session
            if table == 'SEP':
                row['lastupdated'] = refreshed.date().isoformat()
        data[table].extend(rows)
    for row in data['TICKERS']:
        row['lastpricedate'] = session
    start = str(PriceWindow.through(session).start)
    data['SFP'][:] = [row for row in data['SFP'] if row['date'] >= start]
    monkeypatch.setattr(operational_snapshot, 'source_final_session', lambda now=None: session)
    monkeypatch.setattr(operational_snapshot, '_now', lambda: refreshed + timedelta(hours=4))
    monkeypatch.setattr(calendar, 'latest_closed_session', lambda now=None: session)
    return session
