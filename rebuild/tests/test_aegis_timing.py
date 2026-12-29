"""Offline opening qualification against the complete guarded PAPER execution path."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest

from stocker_batch import aegis_paper, execution, paper_buy, paper_coordination, paper_morning, paper_sell
from stocker_batch import rc1_approval, rc1_budget, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from aegis_timing import EMPIRICAL, TimedBroker
from test_aegis_continuation import _advance, _args, _following, _opening
from test_aegis_paper import case
from test_rc1_admission import reference
from test_rc1_approval import journal
from test_rc1_issuer_reference import COMMON, asset
from test_testudo import position


def _setup(patch, target=1., *, full=True):
    observe = v3_broker.observe
    broker, mandate, close = case(patch, target=target)
    patch.setattr(v3_broker, "observe", observe)
    broker.history = {}
    mandate = replace(mandate, recurring=True, last=mandate.first + timedelta(days=14))
    if not full:
        return TimedBroker(patch, broker), mandate, close
    broker.cash = D("125000")
    broker.last_equity = str(broker.cash)
    mandate = replace(mandate, cash=broker.cash)
    ids = "ABCDEFGHIJKLMNOPQRST"
    broker.assets = {k * 3: UUID(int=i) for i, k in enumerate(ids, 101)} | {"BIL": mandate.bill}
    reference(patch, broker.assets, paper_morning.utcnow())
    portfolio = position(ids)
    marks = {k: close.marks["A"].model_copy(update=dict(symbol=k * 3, raw_close=D(100),
                                                      asset_id=broker.assets[k * 3])) for k in ids}
    rows = {k: close.market.securities["A"].model_copy(update=dict(ticker=k * 3, issuer_id=k, raw_close=D(100)))
            for k in ids}
    instruments = {s: (asset(s, number=uid.int), COMMON, portfolio.book.session)
                   for s, uid in broker.assets.items() if s != "BIL"}
    market = close.market.model_copy(update=dict(securities=rows))
    close = replace(close, portfolio=portfolio, nav=D(20000), market=market,
                    marks=marks | {"BIL": close.marks["BIL"]}, instruments=instruments)
    return TimedBroker(patch, broker), mandate, close


def _next(patch, timing, close, target):
    close = _following(timing.broker, close, target)
    book = close.portfolio.book.model_copy(update=dict(cash=D(0)))
    _advance(timing.broker, patch)
    return replace(close, portfolio=close.portfolio.model_copy(update=dict(book=book)), nav=D(20000))


def _verify(journal, timing, mandate, close, sides):
    result = _opening(journal, timing.client, mandate, close)
    count, calls = len(sides), len(timing.calls)
    print(f"{timing.broker.session} {count} orders, {calls} calls, {timing.elapsed:.3f}s, "
          f"{timing.partials} partial responses, {timing.stale} stale reads")
    assert result == dict(status="verified", opening=str(timing.broker.session), filled=count)
    assert [row["side"] for row in timing.posts] == sides
    identities = {row["client_order_id"] for row in timing.posts}
    assert len(identities) == len(timing.proof_times) == count
    claims = journal.execute(f"SELECT client_order_id FROM {paper_coordination.CLAIMS}")
    assert {oid for oid, in claims} == set(timing.broker.accepted)
    assert list(timing.charges.values()) == [calls] and calls <= rc1_budget.LIMIT
    assert (calls - count) * .5 <= timing.elapsed < 780
    assert not rc1_approval.pending(journal) and timing.broker.cash >= 0


def test_formation_and_paired_full_switch_with_observed_delays(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch)
    stocks = set(timing.broker.assets) - {"BIL"}
    for target, sides in ((1., ["buy"] * 20), (0., ["sell"] * 20 + ["buy"]), (1., ["sell"] + ["buy"] * 20)):
        if timing.broker.accepted:
            close = _next(monkeypatch, timing, close, target)
        timing.start(delays=EMPIRICAL, partial=True, first_intent=65.344, spacing=10.409)
        _verify(journal, timing, mandate, close, sides)
        assert timing.post_times[0] == pytest.approx(65.344)
        for before, after in zip(timing.proof_times[:-1], timing.post_times[1:], strict=True):
            assert after - before >= 10.409 - 1e-9
        assert timing.partials > 0 and len(timing.activity) == 2 * len(sides)
        assert set(timing.broker.held) == (stocks if target else {"BIL"})
    close = _next(monkeypatch, timing, close, 1.)
    timing.start()
    _verify(journal, timing, mandate, close, [])


def test_mixed_rotation_waits_for_posted_sale(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch, .375, full=False)
    timing.start()
    _verify(journal, timing, mandate, close, ["buy"] * 4)
    close = _following(timing.broker, close, .375, rotate=True)
    _advance(timing.broker, monkeypatch)
    timing.start(delays=(1., 2.), partial=True, lag_side="sell", cash_lag=3., posting=4.)
    _verify(journal, timing, mandate, close, ["sell", "buy"])
    assert timing.stale and [order["symbol"] for order in timing.posts] == ["AAA", "CCC"]


def test_unresolved_partial_only_looks_up_the_original_id(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch)
    timing.start(delays=(180.,), partial=True)
    args = _args(journal, timing.client, mandate, close)
    assert aegis_paper.opening(*args)["status"] == "unknown"
    order, = timing.posts
    oid = order["client_order_id"]
    saved, = journal.execute(f"SELECT result FROM {execution.INTENTS} WHERE client_order_id=%s", (oid,)).fetchone()
    assert saved["status"] == "unknown" and saved["broker_status"] == "partially_filled"
    assert aegis_paper.recover(*args)["status"] == "unknown"
    assert len(timing.posts) == 1 and set(timing.broker.lookups) == {oid}


def test_repeated_slowest_fill_stops_with_a_verified_prefix(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch)
    timing.start(delays=(max(EMPIRICAL),), partial=True, posting=5., cash_lag=3.,
                 first_intent=65.344, spacing=10.409)
    result = _opening(journal, timing.client, mandate, close)
    assert result["status"] == "blocked" and result["reason"] == "RC1_OPENING_BUDGET_EXHAUSTED"
    assert result["filled"] == len(timing.posts) == len(timing.proof_times) == 8
    assert result["purchases"] == 20 and result["unknown_orders"] == 0
    assert rc1_approval.pending(journal) and not timing.events and timing.elapsed < 780
    assert len(timing.calls) < rc1_budget.LIMIT
    assert journal.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (8,)
    assert journal.execute(f"SELECT count(*) FROM {paper_coordination.CLAIMS}").fetchone() == (8,)


def test_late_start_stops_before_submission(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch)
    timing.start(startup=660.)
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_BUDGET_EXHAUSTED"):
        _opening(journal, timing.client, mandate, close)
    assert not timing.posts and not timing.broker.accepted


def test_stale_clock_stops_before_submission(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch)
    timing.start(skew=5.)
    result = _opening(journal, timing.client, mandate, close)
    assert result["status"] == "blocked" and result["reason"] == "PAPER_MARKET_NOT_OPEN_FOR_SESSION"
    assert not timing.posts and not timing.broker.accepted


def test_lagging_power_after_sale_and_each_purchase(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch, target=0.)
    timing.start()
    _verify(journal, timing, mandate, close, ["buy"])
    close = _next(monkeypatch, timing, close, 1.)
    timing.start(posting=5.)
    _verify(journal, timing, mandate, close, ["sell"] + ["buy"] * 20)
    assert timing.stale >= 20
    close = _next(monkeypatch, timing, close, 0.)
    timing.start(posting=2., cash_lag=4., lag_side="sell")
    _verify(journal, timing, mandate, close, ["sell"] * 20 + ["buy"])
    assert timing.stale >= 20


def test_stall_after_preflight_leaves_too_little_time_to_verify_sale(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch, target=0.)
    timing.start()
    _verify(journal, timing, mandate, close, ["buy"])
    close = _next(monkeypatch, timing, close, 1.)
    timing.start(first_intent=765.)
    result = _opening(journal, timing.client, mandate, close)
    assert result["status"] == "blocked" and result["reason"] == "RC1_OPENING_BUDGET_EXHAUSTED"
    assert not timing.posts and timing.elapsed == 765.
    assert not journal.execute(f"SELECT FROM {execution.INTENTS} WHERE kind='paper_exit'").fetchall()


def test_unposted_sale_proceeds_never_fund_buys(journal, monkeypatch):
    timing, mandate, close = _setup(monkeypatch, target=0.)
    timing.start()
    _verify(journal, timing, mandate, close, ["buy"])
    close = _next(monkeypatch, timing, close, 1.)
    timing.start(posting=900.)
    result = _opening(journal, timing.client, mandate, close)
    assert result["status"] == "blocked" and result["reason"] == "RC1_BUYING_POWER_INVALID"
    assert result["filled"] == 1 and result["unknown_orders"] == 0
    assert [o["side"] for o in timing.posts] == ["sell"]
    assert timing.stale and rc1_approval.pending(journal)


@pytest.mark.parametrize("delay", [0., 3.])
def test_confirmed_buy_with_stuck_power_keeps_the_fill_and_stops(journal, monkeypatch, delay):
    timing, mandate, close = _setup(monkeypatch)
    timing.start(delays=(delay,), posting=900.)
    result = _opening(journal, timing.client, mandate, close)
    assert result["status"] == "blocked" and result["reason"] == "RC1_BUYING_POWER_INVALID"
    assert result["filled"] == 1 and result["unknown_orders"] == 0
    order, = timing.posts
    oid = order["client_order_id"]
    assert set(timing.broker.lookups) == ({oid} if delay else set())
    assert timing.stale and rc1_approval.pending(journal)
    (saved,), = journal.execute(f"SELECT result FROM {execution.INTENTS}").fetchall()
    assert saved["status"] == "reconciled" and saved["broker_status"] == "filled"
    assert saved["client_order_id"] == oid and saved["broker_order_id"] == timing.broker.accepted[oid]["id"]


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_last_guard_stall_refuses_committed_claim_before_transport(journal, monkeypatch, side):
    timing, mandate, close = _setup(monkeypatch, target=0.)
    if side == "sell":
        timing.start()
        _verify(journal, timing, mandate, close, ["buy"])
        close = _next(monkeypatch, timing, close, 1.)
    timing.start()
    module = paper_buy if side == "buy" else paper_sell
    submit = module.submit_order

    def delayed(client, deadline, order, *, claim):
        assert claim and order["side"] == side
        guard = client.guard

        def stall():
            timing.wait(deadline - timing.elapsed - 1.)
            return guard()

        with monkeypatch.context() as patch:
            patch.setattr(client, "guard", stall)
            return submit(client, deadline, order, claim=claim)

    monkeypatch.setattr(module, "submit_order", delayed)
    result = _opening(journal, timing.client, mandate, close)
    assert result["status"] == "blocked" and result["reason"] == "RC1_AUTOMATION_HELD"
    assert not timing.posts and 778 < timing.elapsed < 780
    (saved,), = journal.execute(f"SELECT result FROM {execution.INTENTS} WHERE result->>'target_session'=%s",
                                (str(timing.broker.session),)).fetchall()
    assert saved["status"] == "blocked" and saved["reason"] == "RC1_AUTOMATION_HELD"
    assert not journal.execute(f"SELECT FROM {paper_coordination.CLAIMS} WHERE client_order_id=%s",
                               (saved["client_order_id"],)).fetchall()
