"""A verified Friday opening may feed a fresh weekend preview, never a new order."""

from datetime import timedelta
from decimal import Decimal

import pytest

from stocker_batch import aegis_paper as engine, paper_coordination, paper_morning
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_aegis_continuation import _args, _following, _start
from test_rc1_approval import journal
from test_testudo_account import Offline


@pytest.mark.parametrize("offset", [1, 2])
def test_weekend_preview_reproves_the_previous_session(journal, monkeypatch, offset):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, 0.)
    prior, opening = close.reading.session, close.reading.next_open
    cal = closing_calendar(prior)
    now = cal.session_close(prior).to_pydatetime() + timedelta(days=offset)
    assert prior < now.date() < opening
    broker.history[prior] = broker.snapshot().activity
    broker.session, broker.timestamp = now.date(), now.isoformat()
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)

    def request(path, **kwargs):
        assert not kwargs.get("order")
        if path == "/v2/clock":
            return dict(is_open=False, timestamp=now.isoformat(), next_open=cal.session_open(opening).isoformat(),
                        next_close=cal.session_close(opening).isoformat())
        return Offline.request(broker, path, **kwargs)

    monkeypatch.setattr(broker, "request", request)
    args = _args(journal, broker, mandate, close)
    assert engine.preflight(*args) == dict(status="ready", opening=str(opening),
                                           exposure="0", sales=3, proposed=1)
    with pytest.raises(PaperReadBlocked):
        engine.opening(*args)
    broker.cash += Decimal(".01")
    with pytest.raises(PaperReadBlocked):
        engine.preflight(*args)
    broker.cash -= Decimal(".01")
    broker.history[prior] = ()
    with pytest.raises(PaperReadBlocked):
        engine.preflight(*args)
    assert len(broker.accepted) == 4
    assert not paper_coordination.find_session_approval(journal, broker.account_id, opening)
