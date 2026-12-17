from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from stocker_batch import figi, rc1_schedule as job
from stocker_batch.planning import PlanningRefused
from test_figi import BRK
from test_rc1_schedule import ENV, START, DAY, DONE


def test_large_first_inventory_finishes_before_close_without_review(monkeypatch, capsys):
    current = START.replace(hour=17, minute=30)

    def observe(dsn, day):
        nonlocal current
        assert day.isoformat() == DAY
        current += timedelta(seconds=1328 * 2.5)
        return dict(status="classified", session=DAY)

    evening = Mock(return_value=DONE)
    monkeypatch.setattr(job.rc1_rehearsal, "evening", evening)
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", observe)
    assert job.supervise(ENV, clock=lambda: current, inventory_only=True) == 0
    assert '"status": "classified"' in capsys.readouterr().out
    evening.assert_not_called()
    current = START
    assert job.supervise(ENV, clock=lambda: current, inventory_only=True) == 1
    assert "RC1_OUTSIDE_WINDOW" in capsys.readouterr().err
    evening.assert_not_called()


@pytest.mark.parametrize("case,expected", [
    (401, "RC1_FIGI_ACCESS_DENIED"), (403, "RC1_FIGI_ACCESS_DENIED"),
    (400, "RC1_FIGI_RESPONSE_INVALID"), (429, "RC1_FIGI_UNAVAILABLE"),
    (503, "RC1_FIGI_UNAVAILABLE"), (b"bad", "RC1_FIGI_RESPONSE_INVALID"),
    (b"[]", "RC1_FIGI_RESPONSE_INVALID"), (b'[{"error":"denied"}]', "RC1_FIGI_RESPONSE_INVALID"),
])
def test_classification_errors(case, expected):
    mapper = figi.Mapper()
    if isinstance(case, int):
        mapper._http.open = Mock(side_effect=HTTPError("local", case, "secret", {}, None))
    else:
        mapper._http.open = Mock(return_value=BytesIO(case))
    with pytest.raises(PlanningRefused) as error:
        mapper.lookup((BRK,))
    assert error.value.reason == expected and "secret" not in str(error.value)


def test_permanent_failure_alerts_without_retry(monkeypatch, capsys):
    failure = dict(status="blocked", reason="RC1_FIGI_ACCESS_DENIED")
    monkeypatch.setattr(job.rc1_universe, "refresh_summary", Mock(return_value=failure))
    wait = Mock()
    assert job.supervise(ENV, clock=lambda: START, wait=wait) == 1
    assert failure["reason"] in capsys.readouterr().err
    wait.assert_not_called()
