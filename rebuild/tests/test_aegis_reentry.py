"""A quiet opening is atomic. Every verification rechecks previously posted cash."""

from datetime import timedelta
from decimal import Decimal

import pytest

from stocker_batch import aegis_paper, execution, paper_coordination, paper_morning
from stocker_batch import rc1_approval, rc1_opening_cash, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _advance, _args, _following, _latest, _opening, _start
from test_aegis_settlement import _credit, _earned, _observe
from test_rc1_approval import journal


def test_reentry_checks_prior_posting(journal, monkeypatch):
    broker, mandate, close, right = _earned(journal, monkeypatch)
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    gross_day = broker.session
    gross = _credit(right, gross_day)
    assert _opening(journal, broker, mandate, close)["status"] == "verified"

    # The dividend posted after that opening. The next opening sees both postings.
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    broker.history[gross_day] += v3_broker.capture(gross_day, [gross])
    broker.cash += right.gross - Decimal(".14")
    today = [_credit(right, broker.session, activity_type="DIVFT", net_amount="-0.14", id="tax")]
    _observe(broker, monkeypatch, today)
    assert _opening(journal, broker, mandate, close)["status"] == "verified"
    args = _args(journal, broker, mandate, close)
    selected, _ = _latest(journal, broker)
    account = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
    assert account.cash_review.links[0].posted == gross_day

    reads = []
    history = v3_broker.activity_history

    def track_history(client, day):
        reads.append(day)
        return history(client, day)

    monkeypatch.setattr(v3_broker, "activity_history", track_history)
    assert rc1_opening_cash.recheck(journal, account, broker) is None
    assert gross_day in reads

    for postings in ([gross], [], [dict(gross, net_amount="1.39")]):
        broker.history[gross_day] = v3_broker.capture(gross_day, postings)
        for verify in (aegis_paper.recover, aegis_paper.opening):
            reads.clear()
            if postings == [gross]:
                assert verify(*args)["status"] == "verified"
            else:
                with pytest.raises(PaperReadBlocked, match="^RC1_OPENING_CASH_UNCONFIRMED$"):
                    verify(*args)
            assert gross_day in reads
        if postings == [gross]:
            assert rc1_opening_cash.recheck(journal, account, broker) is None
        else:
            with pytest.raises(PaperReadBlocked, match="^RC1_OPENING_CASH_UNCONFIRMED$"):
                rc1_opening_cash.recheck(journal, account, broker)
        assert len(broker.accepted) == 4

    # Restoring the gross receipt cannot excuse a changed withholding receipt.
    broker.history[gross_day] = v3_broker.capture(gross_day, [gross])
    today[0] = dict(today[0], id="changed")
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*args)


def _assert_no_attempt(journal, session):
    for table in (paper_coordination.APPROVALS, execution.PREFLIGHT):
        assert journal.execute(f"SELECT 1 FROM {table} WHERE target_session=%s", (session,)).fetchone() is None
    assert journal.execute(f"""
        SELECT 1 FROM {execution.INTENTS} WHERE result->>'target_session'=%s
    """, (str(session),)).fetchone() is None


@pytest.mark.parametrize("cut", ["no_approval", "after_approval", "after_receipt"])
def test_quiet_interrupt(journal, monkeypatch, cut):
    broker, mandate, close = _start(journal, monkeypatch)
    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    args = _args(journal, broker, mandate, close)
    accepted = len(broker.accepted)

    def stop(*args, **kwargs):
        raise InterruptedError

    if cut != "no_approval":
        method = "run" if cut == "after_approval" else "_verify"
        with monkeypatch.context() as patch:
            patch.setattr(rc1_supervised, method, stop)
            with pytest.raises(InterruptedError):
                aegis_paper.opening(*args)
        assert paper_coordination.find_session_approval(journal, broker.account_id, broker.session) is None
    _assert_no_attempt(journal, broker.session)

    # Recovery after the opening window must inspect all statuses without submitting.
    now = paper_morning.utcnow() + timedelta(minutes=15)
    broker.timestamp = now.isoformat()
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
    request = broker.request
    all_status_queries = []

    def read_only(path, **kwargs):
        assert kwargs.get("order") is None
        if path.startswith("/v2/orders?status=all"):
            all_status_queries.append(path)
            return []
        return request(path, **kwargs)

    monkeypatch.setattr(broker, "request", read_only)
    for _ in range(2):
        result = aegis_paper.recover(*args, complete=lambda _: None)
        assert result["status"] == "verified" and result["filled"] == 0
    assert not rc1_approval.pending(journal)
    assert len(all_status_queries) == 2

    close = _following(broker, close, .375)
    _advance(broker, monkeypatch)
    next_day = _opening(journal, broker, mandate, close)
    assert next_day["status"] == "verified" and next_day["filled"] == 0
    assert len(broker.accepted) == accepted
