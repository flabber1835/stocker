"""Previously settled events remain comparable after a change of scope."""

from decimal import Decimal as D

from stocker_batch import rc1_collect
from stocker_batch.planning import closing_calendar
from test_rc1_rehearsal_actions import ID, _held_successor, rehearsal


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
