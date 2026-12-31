"""Check every dashboard bell against the same XNYS schedule used by the engine."""

from datetime import date
from pathlib import Path

from stocker_batch.planning import closing_calendar


SCHEDULE = Path(__file__).resolve().parents[1] / "aegis_corona" / "calendar.json"


def calendar_text():
    """UTC milliseconds, alternating open and close. Keep each month on its own line."""
    start, end = date(2024, 1, 1), date(2035, 12, 31)
    calendar = closing_calendar(start)
    months = {}
    for session in calendar.sessions_in_range(start, end):
        row = months.setdefault((session.year, session.month), [])
        for stamp in calendar.session_open(session), calendar.session_close(session):
            row.append(str(int(stamp.timestamp()) * 1000))
    return "[\n" + ",\n".join("  " + ",".join(row) for row in months.values()) + "\n]\n"


def test_dashboard_bells_match_every_pinned_exchange_session():
    assert SCHEDULE.read_text(encoding="ascii") == calendar_text()
