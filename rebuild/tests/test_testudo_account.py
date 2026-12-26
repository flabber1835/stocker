"""Offline broker fixtures and a disposable execution journal for Testudo."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest

from stocker_batch import execution, paper_coordination, paper_morning, postgres, rc1_approval, rc1_paper_check
from stocker_batch import rc1_posted, rc1_preview, rc1_supervised, testudo_account as check, v3_broker
from stocker_batch.alpaca_paper import PaperAccount, PaperReadBlocked
from stocker_batch.rc1_targets import Account
from test_rc1_approval import OPEN, historical_baseline, journal
from test_rc1_handoff import Broker
from test_rc1_opening_cash import NEXT, postings, reviewed


ASSETS = {"A": UUID(int=7), "BIL": UUID(int=8), "B": UUID(int=9)}
PIN = dict(expected_account=Broker.account_id, expected_bill=ASSETS["BIL"])


class Offline(Broker):
    multiplier = "1"

    def account(self, model=PaperAccount):
        return model.model_validate(dict(id=self.account_id, currency="USD", cash=str(self.cash),
                                         equity=self.last_equity, status=self.status, last_equity=self.last_equity,
                                         trading_blocked=False, account_blocked=False, trade_suspended_by_user=False,
                                         buying_power=str(self.cash), multiplier=self.multiplier))


@pytest.fixture
def client(monkeypatch):
    broker = Offline(OPEN, ASSETS, price=100, interrupt=None)
    broker.cash = Decimal(400)
    broker.held = {"A": Decimal(16)}
    broker.pages = {}

    def observe(*args, **kwargs):
        snapshot = broker.snapshot()
        activity = v3_broker.capture(broker.session, broker.pages.get(broker.session, []))
        return replace(snapshot, activity=snapshot.activity + activity)

    def history(_, day):
        rows = broker.pages.get(day, [])
        return rows, v3_broker.capture(day, rows)

    monkeypatch.setattr(v3_broker, "observe", observe)
    monkeypatch.setattr(v3_broker, "activity_history", history)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: datetime.combine(
        broker.session, datetime.min.time(), timezone.utc) + timedelta(hours=14, minutes=31))
    return broker


def inventory(client):
    return Account(account=client.account_id, session=str(client.session), prior_equity=client.last_equity,
                   cash=str(client.cash), assets=ASSETS, balances={s: str(q) for s, q in client.held.items()}, quotes={})


def record(db, client, monkeypatch, *, account=None, band=False, mixed=False, testudo=True, source=None):
    account = account or inventory(client)
    day = account.session
    proposal = dict(account=account.model_dump(mode="json"), session=str(day), exposure="0.55", legs=[])
    if testudo:
        proposal.update(testudo="e" * 64)
    if source:
        proposal.update(source)
    if band or mixed:
        proposal.update(entry_slots={}, ownership={
            "BIL": dict(security_id="BIL", asset_id=str(ASSETS["BIL"]), episodes=[]),
            **{name: dict(security_id=name, asset_id=str(ASSETS[name]), episodes=[
                dict(slot=i, issuer_id=name, entry_session=str(day - timedelta(days=1)))])
               for i, name in enumerate(client.held)}})
        proposal["legs"].append(dict(symbol="A", starting_shares="16", shares="7.2", retain="8.8",
                                     asset_id=str(ASSETS["A"])))
    if band:
        proposal.update(deficits={"B": "0.1"})
    if mixed:
        proposal.update(funding=rc1_posted.POLICY)
        proposal["legs"].append(dict(symbol="BIL", starting_shares="0", notional="500", asset_id=str(ASSETS["BIL"])))
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    with monkeypatch.context() as fake:
        fake.setattr(rc1_paper_check, "_read", lambda *_: saved)
        historical_baseline(fake, account)
        approved = rc1_approval.approve(db, client, "planning", day - timedelta(days=1), account, saved["request_id"])
        if mixed:
            def stop_before_funding(*args):
                raise InterruptedError

            fake.setattr(rc1_posted, "_proof", stop_before_funding)
            with pytest.raises(InterruptedError):
                rc1_supervised.run(db, client, "open", day, saved["request_id"], "planning")
        else:
            result = rc1_supervised.run(db, client, "open", day, saved["request_id"], "planning")
            assert result["status"] == "verified"
    return dict(PIN, approval_id=approved["approval_id"],
                expected_digest=sha256(postgres.canonical_json(proposal)).hexdigest())


def test_first_requires_empty_bound_unlevered_account(journal, client):
    client.cash = Decimal(2000)
    client.held = {}
    account = inventory(client)
    first = check.first(journal, client, account, **PIN)
    assert first.account == account and first.prior_exposure is None
    assert first.multiplier == 1 and first.buying_power == 2000
    for bad in (dict(expected_bill=UUID(int=22)), dict(expected_account=UUID(int=23))):
        with pytest.raises(PaperReadBlocked):
            check.first(journal, client, account, **(PIN | bad))
    client.multiplier = "2"
    with pytest.raises(PaperReadBlocked):
        check.first(journal, client, account, **PIN)
    client.multiplier = "1"
    client.held = {"A": Decimal(1)}
    with pytest.raises(PaperReadBlocked):
        check.first(journal, client, account, **PIN)
    assert not client.accepted


def test_net_dividend_requires_posting_and_cannot_be_reused(journal, client, monkeypatch):
    proof = record(journal, client, monkeypatch)
    client.session, client.cash = NEXT, Decimal(401)
    account = reviewed(client)
    rows = postings(NEXT)
    for unproven in ([], rows[:1], [dict(rows[0], status="pending"), rows[1]]):
        client.pages[NEXT] = unproven
        with pytest.raises(PaperReadBlocked):
            check.continuation(journal, client, account, **proof)
    client.pages[NEXT] = rows
    verified = check.continuation(journal, client, account, **proof)
    assert verified.prior_exposure == Decimal(".55")
    assert verified.account.cash == verified.buying_power == 401
    proof = record(journal, client, monkeypatch, account=account)
    client.session, client.cash = NEXT + timedelta(days=1), Decimal(402)
    client.pages[client.session] = postings(client.session)
    with pytest.raises(PaperReadBlocked, match="RC1_OPENING_CASH_UNCONFIRMED"):
        check.continuation(journal, client, reviewed(client, client.session, before="401"), **proof)
    assert not client.accepted


def test_gap_rechecks_every_day_and_pins_the_prior_proposal(journal, client, monkeypatch):
    proof = record(journal, client, monkeypatch)
    client.session = OPEN + timedelta(days=5)
    account = inventory(client)
    with pytest.raises(PaperReadBlocked):
        check.continuation(journal, client, account, **proof)
    recovery = account.model_copy(update={"recover_from": OPEN})
    assert check.continuation(journal, client, recovery, **proof).account == recovery
    with journal.transaction(force_rollback=True):
        journal.execute(f"UPDATE {paper_coordination.APPROVALS} SET rc1_verified_at=NULL")
        with pytest.raises(PaperReadBlocked):
            check.continuation(journal, client, recovery, **proof)
    with pytest.raises(PaperReadBlocked):
        check.continuation(journal, client, recovery, **dict(proof, expected_digest="1" * 64))
    with pytest.raises(PaperReadBlocked):
        check.continuation(journal, client, recovery.model_copy(update={"fractional_history": {}}), **proof)
    client.pages[NEXT] = postings(NEXT)
    with pytest.raises(PaperReadBlocked):
        check.continuation(journal, client, recovery, **proof)


def test_another_strategy_cannot_be_the_predecessor(journal, client, monkeypatch):
    proof = record(journal, client, monkeypatch, testudo=False)
    client.session = NEXT
    with pytest.raises(PaperReadBlocked, match="TESTUDO_ACCOUNT_UNPROVEN"):
        check.continuation(journal, client, inventory(client), **proof)


def test_band_proceeds_require_posted_sale_and_resolved_receipt(journal, client, monkeypatch):
    client.held["B"] = Decimal(1)
    proof = record(journal, client, monkeypatch, band=True)
    posted = check.sale_proceeds(journal, client, session=OPEN, **proof)
    assert posted.account.cash == posted.buying_power == 1120
    assert posted.account.balances == {"A": Decimal("8.8"), "B": Decimal(1)}
    client.session = NEXT
    with pytest.raises(PaperReadBlocked, match="TESTUDO_ACCOUNT_UNPROVEN"):
        check.continuation(journal, client, inventory(client), **proof)
    client.session = OPEN
    client.cash -= 1
    with pytest.raises(PaperReadBlocked):
        check.sale_proceeds(journal, client, session=OPEN, **proof)
    client.cash += 1
    journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"status":"unknown"}}'::jsonb""")
    with pytest.raises(PaperReadBlocked, match="RC1_UNRESOLVED_INTENT"):
        check.sale_proceeds(journal, client, session=OPEN, **proof)
    assert len(client.accepted) == 1


def test_mixed_prefix_can_be_priced_only_before_funding(journal, client, monkeypatch):
    proof = record(journal, client, monkeypatch, mixed=True)
    posted = check.sale_proceeds(journal, client, session=OPEN, **proof)
    assert posted.account.cash == 1120 and posted.account.balances == {"A": Decimal("8.8")}
    selected = rc1_approval.load(journal, client.account_id, OPEN, proof["approval_id"])
    execution.record_preflight(journal, OPEN, selected.saved["request_id"], {"status": "funding"})
    with pytest.raises(PaperReadBlocked):
        check.sale_proceeds(journal, client, session=OPEN, **proof)
    assert len(client.accepted) == 1
