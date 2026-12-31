"""Exercise the held diagnostic against real synthetic earlier-action refusals."""

from copy import deepcopy
from datetime import date
from decimal import Decimal
from traceback import clear_frames

import pytest

from aegis_capture import difference
from stocker_batch import aegis_amendments, aegis_panel, rc1_actions, testudo_collection
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_aegis_amendments import CASH, NATIVE, PAYABLE, _case, _cash
from test_aegis_books import CODE


PRIOR = date(2026, 12, 30)
DAY = date(2026, 12, 31)


def _row(n=1, **kwargs):
    return dict(_cash(n, "2026-12-22", "2027-01-04"), **kwargs)


def _capture(day, rows):
    groups = rows if isinstance(rows, dict) else {CASH: rows}
    return rc1_actions.Capture(*action_window(day, day), groups)


def _refusal(old, new, *, ticker="T0", overlap=None):
    assets = {"id": dict(sid="tracked", ticker=ticker, cusip=CODE)}
    with pytest.raises(PlanningRefused) as stopped:
        aegis_panel._actions(dict(session=str(PRIOR)), DAY, _capture(DAY, new), _capture(PRIOR, old),
                             assets, {"tracked"}, (), overlap=overlap)
    assert stopped.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    return stopped.value


def test_native_refusal_uses_real_screen_and_never_mutates_observations():
    seed, obs, previous = _case(held=True)
    obs.actions.groups[CASH][0]["special"] = False
    old = _cash(9, "2026-12-21", PAYABLE, foreign=False)
    previous.groups[CASH].append(old)
    obs.actions.groups[CASH].append(dict(old, rate=Decimal(".51")))
    snapshot = deepcopy((seed, obs, previous))
    with pytest.raises(PlanningRefused) as failure:
        aegis_amendments.screen(seed, obs, previous, NATIVE)
    assert difference.action_detail(failure.value) == "|T0:cash_dividends:2026-12-21:changed:rate"
    assert (seed, obs, previous) == snapshot


def test_only_scoped_earlier_rows_in_current_processing_window_after_projection():
    old = [_row(), _row(2, process_date="2026-12-23"), _row(3, symbol="UNRELATED", cusip=None)]
    new = [_row(4, ex_date="2026-12-31"), _row(5, process_date="2027-03-31")]
    error = _refusal(old, [_row(9)], overlap=_capture(DAY, new))
    assert difference.action_detail(error) == (
        "|T0:cash_dividends:2026-12-22:removed:none|T0:cash_dividends:2026-12-22:added:none")


def test_typed_field_differences_null_absence_and_untrusted_text():
    old = _row(rate=Decimal("0.50"), special=False)
    new = dict(old, rate=Decimal("0.5"), special=0, foreign=True, effective_date=None,
               **{"|INJECTED": "private", "private": "disclosure"})
    assert difference.action_detail(_refusal([old], [new])) == (
        "|T0:cash_dividends:2026-12-22:changed:effective_date,other,rate,special")


@pytest.mark.parametrize("symbol,ticker", [
    ("NOTINSCOPE", "T0"), ("aapl", "aapl"), ("ABC|MORE", "ABC|MORE"), ("A\n", "A\n"),
    ("A" * 16, "A" * 16), ("A\u0101", "A\u0101"),
])
def test_cusip_only_or_invalid_scoped_symbol_has_no_disclosure(symbol, ticker):
    error = _refusal([], [_row(symbol=symbol)], ticker=ticker)
    assert difference.action_detail(error) == "|UNK:cash_dividends:2026-12-22:added:none"


def test_delivery_only_scope_and_same_id_different_family_are_not_paired():
    old = _row(symbol="UNRELATED", cusip=None, effective_date="2026-12-22",
               stock_movements=[{"symbol": "BRK.B"}])
    new = _row(symbol="BRK.B")
    error = _refusal({"reorganizations": [old]}, [new], ticker="BRK.B")
    assert difference.action_detail(error) == (
        "|BRK.B:cash_dividends:2026-12-22:added:none|BRK.B:reorganizations:2026-12-22:removed:none")


def test_exact_origin_reason_and_actual_differences_required():
    with pytest.raises(PlanningRefused) as other:
        testudo_collection.check_earlier(PRIOR, {"T0"}, set(), _capture(DAY, [_row()]), _capture(PRIOR, []))
    for error in (other.value, ValueError("raw"), PlanningRefused("TESTUDO_PRIOR_ACTION_CONFLICT", "raw")):
        with pytest.raises(ValueError):
            difference.action_detail(error)
    rows = [_row()]
    error = _refusal([], rows)
    error.reason = "WRONG"
    with pytest.raises(ValueError):
        difference.action_detail(error)
    error.reason = "TESTUDO_PRIOR_ACTION_CONFLICT"
    rows.clear()
    with pytest.raises(ValueError):
        difference.action_detail(error)
    error = _refusal([], [_row()])
    clear_frames(error.__traceback__)
    with pytest.raises(ValueError):
        difference.action_detail(error)


def test_duplicate_event_ids_are_never_guessed_and_unknown_families_are_rejected():
    error = _refusal([_row()], [_row(special=True), _row(rate=Decimal("5"))])
    with pytest.raises(ValueError):
        difference.action_detail(error)
    duplicate = _refusal([_row()], [_row(special=True), _row(symbol="UNRELATED", cusip=None)])
    with pytest.raises(ValueError):
        difference.action_detail(duplicate)
    with pytest.raises(ValueError):
        difference._action_rows(_capture(DAY, {"private": [_row()]}), set())
    with pytest.raises(ValueError):
        difference._action_rows(_capture(DAY, []), {"unknown"})


def test_both_event_count_and_maximum_length_are_bounded_on_complete_events():
    event = "|T0:cash_dividends:2026-12-22:added:none"
    for n in (8, 9):
        assert difference.action_detail(_refusal([], [_row(i+1) for i in range(n)])) == (
            event * 8 + ("|MORE" if n == 9 else ""))
    old = [_row(i+1) for i in range(8)]
    new = [dict(row, special=True, foreign=False, process_date="2027-01-05", payable_date="2027-01-05",
                ex_date="2026-12-19", effective_date="2026-12-19", record_date="2026-12-19", currency="CAD",
                symbol="ZZZ", cusip=CODE, rate=5, old_rate=1, new_rate=2, note="hidden") for row in old]
    detail = difference.action_detail(_refusal(old, new))
    assert detail.isascii() and len(detail) <= 1200 and detail.endswith("|MORE")
    assert 1 <= detail.count(":changed:") < 8
    assert all(term.endswith(":changed:currency,effective_date,ex_date,foreign,new_rate,old_rate,other,"
                             "payable_date,process_date,rate,record_date,special,symbol")
               for term in detail.split("|")[1:-1])
