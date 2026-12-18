"""One gross price effect, distinct reviewed terms and separate settlements."""

from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_auto_review as auto, rc1_daily, rc1_integrity, rc1_prices
from stocker_batch import rc1_project, rc1_rehearsal, v3_feed
from stocker_batch.planning import PlanningRefused
from test_rc1_auto_review import _actions, _bar
from test_rc1_rehearsal_actions import rehearsal, restart
from test_v3_feed import CASH, DAY, ID, feed, listing


SECOND = dict(CASH, id=str(UUID(int=8)), rate=D("0.12"), payable_date="2026-12-30", process_date="2026-12-30")


def observe(*rows, **actions):
    return v3_feed.observe(feed(cash_dividends=list(rows), **actions), DAY, {"id": listing()}, allow_groups=True)


def test_review_and_receipt_bind_every_payment_in_canonical_order():
    ordinary = _actions([SECOND, CASH], [CASH, SECOND])
    terms = ordinary["id"]
    assert [(str(t.provider_id), t.per_share, str(t.payable)) for t in terms] == [
        (row["id"], row["rate"], row["payable_date"]) for row in (CASH, SECOND)]
    review = v3_feed.DistributionReview(reference="snapshot", session=str(DAY), listings={"id": listing()},
                                        ordinary=ordinary, unresolved=())
    ref = rc1_daily.review_reference(review, 1700000000, b"r" * 32, b"p" * 8)
    review = review.model_copy(update={"reference": ref})
    original = v3_feed.DistributionReview.model_validate_json(review.model_dump_json())
    evidence = observe(SECOND, CASH)
    original.compare(DAY, evidence)
    rc1_daily.check_automatic(original, rc1_rehearsal.Settlement())
    for changed in ([SECOND], [dict(CASH, rate=D("0.69"))], [dict(CASH, id=str(UUID(int=9))), SECOND],
                    [dict(CASH, payable_date=SECOND["payable_date"]), SECOND]):
        altered = original.model_copy(update={"ordinary": _actions(changed, changed)})
        with pytest.raises(PlanningRefused):
            altered.compare(DAY, evidence)
        with pytest.raises(PlanningRefused):
            rc1_daily.check_automatic(altered, rc1_rehearsal.Settlement())
    with pytest.raises(PlanningRefused):
        _actions([CASH], [CASH, SECOND])
    with pytest.raises(PlanningRefused):
        v3_feed.observe(feed(cash_dividends=[CASH, SECOND]), DAY, {"id": listing()})


@pytest.mark.parametrize("changes", [
    dict(id=ID), dict(id=str(UUID(int=0))), dict(rate=CASH["rate"], payable_date=CASH["payable_date"]),
    dict(special=True), dict(foreign=True), dict(currency="CAD"), dict(sub_type="other"), dict(rate=D(0)),
    dict(declaration_date="2026-11-25"), dict(record_date="2026-11-23"), dict(record_date="2027-01-01"),
    dict(effective_date="2026-11-23"), dict(due_bill_on_date=str(DAY)),
])
def test_invalid_component_blocks_whole_group(changes):
    with pytest.raises(PlanningRefused):
        observe(CASH, SECOND | changes)


def test_split_is_never_an_additional_payment():
    split = dict(symbol="XY", cusip=CASH["cusip"], ex_date=str(DAY), process_date=str(DAY),
                 new_rate=D(2), old_rate=D(1), id=SECOND["id"])
    with pytest.raises(PlanningRefused):
        observe(CASH, forward_splits=[split])


@pytest.mark.parametrize("adjustment,second,valid", [
    ("0.69", "0.12", True), ("0.57", "0.12", False), ("0.12", "0.12", False),
    ("0.57", "0.000001", False),
])
def test_automatic_review_requires_unambiguous_gross_effect(adjustment, second, valid):
    rows = [CASH, dict(CASH, id=SECOND["id"], rate=D(second))]
    ordinary = _actions(rows, rows)
    before = DAY - timedelta(days=1)

    def prices(day):
        quote = rc1_prices.Quotes(raw_open="400", signal_open="400", bars=[
            dict(session=str(day), raw_close="400", signal_close=400., volume=1000000.)])
        return rc1_prices.Prices((day,), {"XY": quote}, {})

    source = Mock()
    source.historical_rows.side_effect = [
        {"XY": {before: _bar(400), DAY: _bar(400)}},
        {"XY": {before: _bar(400 - D(adjustment)), DAY: _bar(400)}}]
    args = source, {"id": listing()}, ordinary, prices(before), prices(DAY)
    if valid:
        assert auto._prices(*args)
    else:
        with pytest.raises(PlanningRefused):
            auto._prices(*args)


def test_grouped_bill_cannot_replay_untyped_unreviewed_or_as_a_combined_payment():
    rows = (CASH, SECOND)
    db = Mock()
    db.execute.return_value = [(UUID(row["id"]), "plan") for row in rows]
    terms = [dict(action=row["id"], payable=row["payable_date"], acquisition=None,
                  event=dict(kind="dividend", security_id="BIL", source=row["id"], per_share=str(row["rate"])))
             for row in rows]
    ordinary = [dict(provider_id=row["id"], per_share=str(row["rate"]), payable=row["payable_date"]) for row in rows]
    evidence = dict(events=[], terms=terms, listings={"BIL": listing(ticker="BIL").model_dump(mode="json")})

    def replay():
        ledger = rc1_integrity._Claims(db)
        ledger.opening(DAY, "plan", evidence, [], {"BIL": D(2)}, scheduled=False)
        return ledger

    with pytest.raises(PlanningRefused):
        replay()
    evidence["distributions"] = dict(reference="review", session=str(DAY), unresolved=[], ordinary={"BIL": ordinary})
    ledger = replay()
    assert len(ledger.expected) == 2
    combined = Mock(action_id=UUID(ID), security_id="BIL", amount=D("1.38"), activity_id="paid",
                    session=DAY + timedelta(days=37))
    with pytest.raises(PlanningRefused):
        ledger.settle(combined)
    del terms[0]["acquisition"]
    with pytest.raises(PlanningRefused):
        replay()


def test_replay_and_settlement_preserve_each_payment(rehearsal):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    shares, = r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone()
    rows = [dict(row, symbol=item["ticker"], cusip=item["cusip"], ex_date=str(r.day),
                 payable_date=due, process_date=due) for row, due in ((CASH, "2026-12-11"), (SECOND, "2026-12-14"))]
    r.actions = {"cash_dividends": rows[::-1]}
    r.review["ordinary"][sid] = [dict(provider_id=row["id"], per_share=str(row["rate"]), payable=row["payable_date"])
                                for row in rows]
    r.close()
    assert restart(r)["status"] == "ready" and r.cash() == 0
    claims = r.db.execute("SELECT action_id::text,amount,payable::text FROM stocker_sim.claims ORDER BY action_id")
    assert claims.fetchall() == [(row["id"], shares * row["rate"], row["payable_date"]) for row in rows]
    with r.db.transaction(force_rollback=True):
        assert r.db.execute("UPDATE stocker_sim.claims SET payable=payable+1 WHERE action_id=%s", (ID,)).rowcount == 1
        assert r.db.execute("""
            UPDATE stocker_sim.opening_actions
            SET evidence=jsonb_set(evidence, '{terms,0,payable}', to_jsonb('2026-12-12'::text))
            WHERE session=%s
        """, (r.day,)).rowcount == 1
        with pytest.raises(PlanningRefused) as refused:
            rc1_project.project(r.db, r.day, r.account)
        assert refused.value.reason == "RC1_RESTART_CONFLICT"

    total = D(0)
    for index, row in enumerate(rows):
        r.next()
        amount = shares * row["rate"]
        total += amount
        posting = dict(account=str(r.account), session=row["payable_date"], action_id=row["id"], activity_id=f"p{index}",
                       security_id=sid, amount=str(amount), balance=str(total), status="posted")
        r.review["settlement"] = {"postings": [posting]}
        r.close()
        assert restart(r)["status"] == "ready" and r.cash() == total
