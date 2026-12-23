"""A reviewed late boundary must reproduce every original economic decision."""

from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace as Record
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_backtest, rc1_formation, rc1_late_distribution as late
from stocker_batch.planning import PlanningRefused
from test_rc1_formation import CASH, DAYS, panel


EX = DAYS[-3]
SOURCE = late.Party(asset=UUID(int=30), ticker="A30", cusip="000000018")
DELIVERED = late.Party(asset=UUID(int=29), ticker="A29", cusip="000000026")
ROW = dict(id=str(UUID(int=51)), ex_date=str(EX), record_date=str(EX), process_date=str(DAYS[-1]),
           payable_date=str(DAYS[-1]), new_rate=D("0.07"), source_rate=D("1"),
           source_symbol=SOURCE.ticker, new_symbol=SOURCE.ticker,
           source_cusip=SOURCE.cusip, new_cusip=SOURCE.cusip)


def reviewed(row=ROW):
    return late.Review(kind="existing-shares-unchanged-delivery-basis-v1", formation="1" * 64,
                       receipt="2" * 64, event=rc1_actions.fingerprint("spin_offs", row), evidence="3" * 64,
                       parent=SOURCE, distributed=DELIVERED, ex=str(EX), ratio="0.07")


@pytest.mark.parametrize("change", [
    dict(id=str(UUID(int=0))), dict(source_rate=D(2)), dict(new_rate=D(".071")),
    dict(new_symbol=DELIVERED.ticker), dict(source_cusip=DELIVERED.cusip),
    dict(ex_date=str(DAYS[-2])), dict(unreviewed_terms=True), dict(source_rate=1),
    dict(record_date=str(DAYS[-2])), dict(payable_date=str(DAYS[-4])),
    dict(effective_date=str(DAYS[-2])), dict(payable_date=None),
])
def test_repinned_contradictory_terms_still_block(change):
    row = ROW | change
    with pytest.raises(PlanningRefused):
        late.boundary(reviewed(row), {"spin_offs": [row]})


@pytest.mark.parametrize("change", [
    dict(asset=SOURCE.asset), dict(ticker=SOURCE.ticker), dict(cusip=SOURCE.cusip), dict(cusip="000000027"),
])
def test_requires_distinct_valid_parties(change):
    other = DELIVERED.model_copy(update=change)
    with pytest.raises(PlanningRefused):
        late.boundary(reviewed().model_copy(update=dict(distributed=other)), {"spin_offs": [ROW]})


def test_complete_scope_and_exact_version_are_required():
    extra = dict(ROW, new_symbol="OTHER", source_symbol="OTHER", source_cusip=DELIVERED.cusip,
                 new_cusip=DELIVERED.cusip, id=str(UUID(int=52)))
    for rows in ([], [ROW, ROW], [ROW, extra], [dict(ROW, id=str(UUID(int=53)))]):
        with pytest.raises(PlanningRefused):
            late.boundary(reviewed(), {"spin_offs": rows})


def test_replay_adds_only_the_unowned_parent_boundary_without_rewriting_formation():
    original = panel()
    key = str(SOURCE.asset)
    stock = original.stocks[key]
    original.stocks[key] = replace(stock, bars=tuple(b.model_copy(update={"volume": 1.}) for b in stock.bars))
    event = late.boundary(reviewed(), {"spin_offs": [ROW]})
    report = rc1_formation.replay(original, CASH)
    corrected = late._compare(original, CASH, reviewed(), event, report)
    assert original.boundaries == {} and corrected.boundaries == {SOURCE.ticker: (event,)}
    assert event.session == EX and event.identity == reviewed().event
    assert corrected.stocks == original.stocks
    assert corrected.histories(len(DAYS) - 1)[str(SOURCE.asset)].bars[-3] is None
    assert original.histories(len(DAYS) - 1)[str(SOURCE.asset)].bars[-3]
    with pytest.raises(PlanningRefused):
        late._compare(original, CASH, reviewed(), event, report | {"trail": []})


@pytest.mark.parametrize("fault", ["missing", "first", "basis", "volume", "overlap", "too_early"])
def test_ambiguous_delivery_or_outside_simulation_blocks_before_replay(monkeypatch, fault):
    data, review = panel(), reviewed()
    key = str(DELIVERED.asset)
    stock = data.stocks[key]
    event = late.boundary(review, {"spin_offs": [ROW]})
    if fault == "missing":
        data.stocks.pop(key)
    elif fault == "first":
        data.stocks[key] = replace(stock, first=EX)
    elif fault == "overlap":
        data.boundaries[DELIVERED.ticker] = (event,)
    elif fault == "too_early":
        review = review.model_copy(update={"ex": DAYS[299]})
    else:
        change = dict(volume=0.) if fault == "volume" else dict(signal_close=1.)
        bars = (*stock.bars[:-4], stock.bars[-4].model_copy(update=change), *stock.bars[-3:])
        data.stocks[key] = replace(stock, bars=bars)
    monkeypatch.setattr(rc1_backtest, "sessions", lambda *_: pytest.fail("unexpected replay"))
    with pytest.raises(PlanningRefused):
        late._compare(data, CASH, review, event, {})


@pytest.mark.parametrize("fault", ["holdings", "entries", "claims", "pending_asset", "pending_security",
                                   "pending_cusip", "leader", "current", "peak",
                                   "state", "decision", "observation", "continued", "index"])
def test_trace_rejects_parent_dependency_or_transient_difference(monkeypatch, fault):
    book = Record(holdings=(), entries=(), pending=(), claims=())
    frame = Record(index=423, market=Record(session=EX), prior=book, current=Record(book=book),
                   state=Record(prices={}), peak=CASH, observation=1, decision=1, continued=[])
    changed = Record(**vars(frame))
    if fault in {"holdings", "entries", "claims"}:
        setattr(book, fault, (Record(security_id=str(SOURCE.asset)),))
    elif fault.startswith("pending_"):
        notice = Record(asset_id=SOURCE.asset if fault == "pending_asset" else DELIVERED.asset,
                        security_id=str(SOURCE.asset if fault == "pending_security" else DELIVERED.asset),
                        cusip=SOURCE.cusip if fault == "pending_cusip" else DELIVERED.cusip)
        book.pending = (Record(notice=notice),)
    elif fault == "leader":
        frame.market.session = DAYS[-4]
        frame.state.prices[str(SOURCE.asset)] = 105.
    else:
        setattr(changed, fault, object())
    original, alternative = Record(days=DAYS), Record(days=DAYS)
    last = Record(**(vars(frame) | dict(index=425, market=Record(session=DAYS[-1]))))
    monkeypatch.setattr(rc1_backtest, "sessions", lambda p, _: iter((frame if p is original else changed, last)))
    with pytest.raises(PlanningRefused):
        list(late._trace(original, alternative, CASH, reviewed()))
