"""The real paired reader against test_ira_evidence's synthetic, GET-only transport."""
import pytest

from aegis_ira import evidence, funding
from test_ira_evidence import _ms, data
from test_ira_observer import BILL, DUMMY, EQUITY, NUMBER, SNAPSHOT


def _at(case, timestamp):
    case.now = _ms(timestamp)
    case.owner["confirmed"] = case.now - 60_000
    case.model["deadline"] = case.now + 240_000
    case.clock["timestamp"] = timestamp
    if case.now < _ms("2026-12-31T14:30:00Z"):
        case.clock.update(is_open=False, next_open="2026-12-31T14:30:00Z")


@pytest.fixture
def case(data):
    data.owner = dict(cash="753.21", settled=True, clear=True, close="2026-12-30", next="2026-12-31",
                      shared_sha256="b" * 64, lineage="a" * 64)
    _at(data, "2026-12-31T14:33:00Z")
    for row in data.first, data.last:
        row.update(cash="753.21", equity="753.21", buying_power="753.21000")
    return data


def _compare(case):
    return funding.compare(DUMMY, NUMBER, case.owner, case.model)


def _blocked(case):
    with pytest.raises(ValueError, match="^Funding rehearsal blocked$") as blocked:
        _compare(case)
    assert blocked.value.__cause__ is blocked.value.__context__ is None


@pytest.mark.parametrize("mask", [0, 2, 4, 6])
@pytest.mark.parametrize("time,window", [("14:29:59.999", "preopen"), ("14:32:00", "opening"),
                                         ("14:44:59.999", "opening")])
def test_only_transfer_unknowns_permitted_and_preserved(case, time, window, mask):
    _at(case, "2026-12-31T" + time + "Z")
    if window == "opening":
        case.owner["confirmed"] = max(case.owner["confirmed"], _ms("2026-12-31T14:32:00Z"))
    for row in case.first, case.last:
        if mask & 2:
            del row["pending_transfer_in"]
        if mask & 4:
            row["pending_transfer_out"] = None
    assert _compare(case) == {"matched": True, "missing": mask, "window": window}
    paths = [path for _, path, _ in case.trading.paths]
    assert paths == (SNAPSHOT + ["/v2/assets/" + EQUITY, "/v2/assets/" + BILL,
                                 "/v2/account/activities?after=2026-12-30T20%3A59%3A59Z&page_size=100"]
                     + SNAPSHOT + ["/v2/clock"])


@pytest.mark.parametrize("cash", ["0.01", "9999999999999999.99"])
def test_owner_subtype_and_positive_boundary_values(case, cash):
    case.owner["cash"] = cash
    for row in case.first, case.last:
        del row["account_type"], row["ira_type"]
        row.update(cash=cash, equity=cash, buying_power=cash)
    assert _compare(case) == {"matched": True, "missing": 0, "window": "opening"}


@pytest.mark.parametrize("patch", [
    {"clear": False}, {"clear": 1}, {"settled": 1}, {"settled": False}, {"approved": True},
    {"confirmed": True}, {"confirmed": -1}, {"confirmed": 1.0}, {"close": "2026-12-29"},
    {"next": "2027-01-04"}, {"shared_sha256": "c" * 64}, {"lineage": "d" * 64},
    *({"cash": value} for value in ("0.00", "-1.00", "0753.21", "753.210", "753.2", "753", "753.21\n",
                                    " 753.21", "+753.21", "７53.21", "1e2", "1" * 17 + ".00", 753.21, None)),
])
def test_wrong_identity_selection_or_noncanonical_cash_never_requests(case, patch):
    case.owner.update(patch)
    _blocked(case)
    assert not case.trading.opened


@pytest.mark.parametrize("reason", ["missing", "expired", "future", "extended", "false_calendar", "mark"])
def test_missing_confirmation_expired_or_invalid_model_never_requests(case, reason):
    if reason == "missing":
        del case.owner["clear"]
    elif reason == "expired":
        case.model["deadline"] = case.now
    elif reason == "future":
        case.owner["confirmed"] = case.now + 1
    elif reason == "extended":
        case.model["deadline"] += 1
    elif reason == "false_calendar":
        case.owner["next"] = case.model["next"] = "2027-01-04"
    else:
        case.model["marks"][0]["raw_close"] = "0"
    _blocked(case)
    assert not case.trading.opened


@pytest.mark.parametrize("stamp", ["2026-12-30T21:45:59Z", "2026-12-31T14:30:00Z",
                                   "2026-12-31T14:31:59.999Z", "2026-12-31T14:45:00Z",
                                   "2026-12-31T21:00:01Z"])
def test_confirmation_before_close_wait_or_outside_allowed_windows(case, stamp):
    _at(case, stamp)
    _blocked(case)
    assert not case.trading.opened


@pytest.mark.parametrize("row,change", [(0, {"account_number": "1ABCD"}), (7, {"id": BILL}),
                                         (0, {"ira_type": "traditional"}), (7, {"account_number": "000000ABCD"})])
def test_identity_mismatch_requires_separate_conflict_stop(case, row, change):
    case.trading.rows[row].update(change)
    assert _compare(case) == {"conflict": True}


@pytest.mark.parametrize("change", [
    {"cash": "753.20", "equity": "753.20", "buying_power": "753.20"},
    {"cash": "753.211", "equity": "753.211"}, {"equity": "753.20"}, {"buying_power": "753.22"},
    {"multiplier": "2"}, {"long_market_value": "0.01"}, {"trading_blocked": True},
    {"pending_transfer_in": "100"}, {"pending_transfer_out": "-100"}, {"accrued_fees": "0.01"},
    {"pending_reg_taf_fees": None}, {"intraday_adjustments": None}, {"accrued_fees": None},
    {"pending_transfer_in": None, "pending_transfer_out": None, "intraday_adjustments": "0.01"},
])
def test_unequal_or_unsettled_broker_amounts_and_unknown_fees_block(case, change):
    for row in case.first, case.last:
        row.update(change)
    _blocked(case)


@pytest.mark.parametrize("reason", ["order", "position", "activity", "changed", "invalid_asset", "clock", "http"])
def test_inventory_or_failed_evidence_cannot_match(case, reason):
    if reason == "order":
        case.trading.rows[3] = case.trading.rows[10] = [{"id": EQUITY}]
    elif reason == "position":
        case.trading.rows[2] = case.trading.rows[9] = [
            dict(asset_class="us_equity", symbol="BIL", asset_id=BILL, side="long", qty="1")]
    elif reason == "activity":
        case.activities.append(dict(id="1::2", activity_type="FILL"))
    elif reason == "changed":
        case.last["buying_power"] = "753.21001"
    elif reason == "invalid_asset":
        case.trading.rows[4]["fractionable"] = False
    elif reason == "clock":
        case.clock["timestamp"] = "2026-12-31T14:32:57Z"
    else:
        case.trading.status = 500
    _blocked(case)


def test_confirmation_during_opening_delay_does_not_carry_forward(case):
    _at(case, "2026-12-31T14:32:00Z")
    _blocked(case)
    assert not case.trading.opened


def test_preopen_account_stale_despite_fresh_broker_clock(case):
    _at(case, "2026-12-31T14:29:00Z")

    def advance():
        if len(case.trading.paths) == 10:
            case.now += 2001
            case.clock["timestamp"] = "2026-12-31T14:29:02.001Z"

    case.trading.after_read = advance
    _blocked(case)
    assert len(case.trading.paths) == 12


def test_elapsed_startup_cannot_reclassify_preparation_as_opening(case, monkeypatch):
    _at(case, "2026-12-31T14:29:59Z")
    original = evidence.inspect

    def delayed(*args, **kwargs):
        case.now = _ms("2026-12-31T14:32:00Z")
        case.clock.update(timestamp="2026-12-31T14:32:00Z", is_open=True, next_open="2027-01-04T14:30:00Z")
        return original(*args, **kwargs)

    monkeypatch.setattr(evidence, "inspect", delayed)
    _blocked(case)
    assert len(case.trading.paths) == 12


@pytest.mark.parametrize("change", ["mask", "mark", "receipt", "expired", "exception"])
def test_malformed_sample_or_changed_final_status_never_leaks(case, monkeypatch, change):
    original = evidence.inspect
    case.model["deadline"] = case.now + 1

    def tamper(*args, **kwargs):
        report, sample = original(*args, **kwargs)
        if change == "mask":
            report["missing"] = 2
        elif change == "mark":
            sample = sample.model_copy(update={"marks": sample.marks[:-1]})
        elif change == "receipt":
            sample = sample.model_copy(update={"receipt": "d" * 64})
        elif change == "expired":
            case.now = case.model["deadline"]
        else:
            raise RuntimeError("PRIVATE " + NUMBER)
        return report, sample

    monkeypatch.setattr(evidence, "inspect", tamper)
    _blocked(case)
