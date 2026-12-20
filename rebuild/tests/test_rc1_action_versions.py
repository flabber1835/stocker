"""Previously settled events remain comparable after a change of scope."""

from decimal import Decimal as D

import pytest

from stocker_batch import rc1_action_versions, rc1_actions, rc1_collect
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_rc1_rehearsal_actions import CASH, ID, _held_successor, rehearsal, restart


def test_revised_conversion_cannot_post_or_publish_under_previous_terms(rehearsal):
    r = rehearsal
    _, source, _, _, row, _, _, _ = _held_successor(r)
    r.close()
    previous = r.day
    r.next()
    future = closing_calendar(r.day).next_session(r.day).date()
    payment = dict(account=str(r.account), session=str(r.day), action_id=ID, activity_id="merged",
                   security_id=source, amount="281.25", balance="281.25", status="posted")
    r.review["settlement"] = dict(postings=[payment])
    for change in (dict(effective_date=str(future)), dict(acquirer_symbol="OTHER"),
                   dict(acquiree_symbol="FORMER", acquirer_symbol="RENAMED"), dict(cash_rate=D(3))):
        r.actions = {"stock_and_cash_mergers": [row | change]}
        assert r.run().get("reason") == "RC1_PRIOR_ACTION_CONFLICT"
        assert rc1_collect.latest(r.db)[0] == previous and r.cash() == 0
        assert r.db.execute("SELECT activity_id FROM stocker_sim.claims WHERE action_id=%s", (ID,)).fetchone() == (None,)
        assert not r.db.execute("SELECT 1 FROM stocker_sim.opening_actions WHERE session=%s", (r.day,)).fetchone()
    r.actions = {"stock_and_cash_mergers": [row]}
    r.close()
    assert r.cash() == D("281.25")
    assert r.run()["status"] == "projected"
    assert r.cash() == D("281.25")


@pytest.mark.parametrize("legacy", [False, True])
def test_sold_stock_dividend_remains_in_scope_on_next_opening(rehearsal, legacy):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    symbol = item["ticker"]
    # Trigger a single exit before the ex-date. Other stocks remain held.
    quote = r.prices.equities[symbol]
    bar = quote.bars[0].model_copy(update=dict(raw_close=D(200), signal_close=200.))
    r.prices.equities[symbol] = quote.model_copy(update=dict(bars=(bar,)))
    r.close()
    assert [lot["security_id"] for lot in r.plan["shadow_book"]["holdings"] if lot["exit_reason"]] == [sid]
    r.next()
    ex = r.day
    payable = str(closing_calendar(ex).next_session(ex).date())
    row = dict(CASH, symbol=symbol, cusip=item["cusip"], ex_date=str(ex), process_date=payable,
               payable_date=payable, rate=D("0.57"))
    r.actions = {"cash_dividends": [row]}
    r.review["ordinary"][sid] = dict(per_share="0.57", payable=payable)
    r.close()
    assert sid not in r.plan["action_tickers"]
    claim, = r.plan["shadow_book"]["claims"]
    assert claim["security_id"] == sid and claim["source"] == ID
    if legacy:
        r.db.execute("UPDATE stocker_sim.opening_actions SET evidence=evidence-'dividend_versions' WHERE session=%s",
                     (ex,))
    assert restart(r)["status"] == "ready"
    prior = rc1_actions.Capture(*action_window(ex, ex), r.actions)
    r.next()
    cash = r.cash()
    missing = rc1_actions.Capture(*action_window(r.day, r.day), {})
    with pytest.raises(PlanningRefused, match="changed action"):
        rc1_action_versions.verify(r.db, r.day, missing, prior=prior)
    # Once the processing window rolls past this payment, its absence is expected.
    expired = rc1_actions.Capture(closing_calendar(r.day).next_session(r.day).date(), missing.end, {})
    rc1_action_versions.verify(r.db, r.day, expired, prior=prior)
    if not legacy:
        shifted = row | dict(process_date="2026-12-15")
        r.actions = {"cash_dividends": [shifted]}
        assert r.run().get("reason") == "RC1_PRIOR_ACTION_CONFLICT"
    for change in (dict(rate=D("1.57")), dict(payable_date="2026-12-30"),
                   dict(symbol="OTHER"), dict(ex_date="2026-12-30"), dict(foreign=True)):
        r.actions = {"cash_dividends": [row | change]}
        assert r.run().get("reason") == "RC1_PRIOR_ACTION_CONFLICT"
        assert rc1_collect.latest(r.db)[0] == ex and r.cash() == cash
        assert not r.db.execute("SELECT 1 FROM stocker_sim.opening_actions WHERE session=%s", (r.day,)).fetchone()
    r.actions = {"cash_dividends": [row]}
    r.close()
    assert not r.plan["shadow_book"]["claims"]
    assert restart(r)["status"] == "ready"
    assert r.db.execute("SELECT activity_id FROM stocker_sim.claims WHERE action_id=%s", (ID,)).fetchone() == (None,)
