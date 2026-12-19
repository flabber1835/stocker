from dataclasses import replace
from datetime import date, datetime, timezone
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import execution, paper_morning, rc1_auto_open as auto, rc1_paper_check as check
from stocker_batch import rc1_preview, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_supervised import setup

TODAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 14, 32, tzinfo=timezone.utc)
MANDATE = auto.Mandate(UUID(int=901), UUID(int=77), UUID(int=8), TODAY, TODAY)


def continuation(db, monkeypatch, *, quiet=False):
    client, digest = setup(monkeypatch, db, quiet=quiet)
    assert rc1_supervised.run(db, client, "open", OPEN, digest, "planning")["status"] == "verified"
    history = client.snapshot().activity
    monkeypatch.setattr(v3_broker, "activity_history", lambda c, d: ([], history) if d == OPEN else ([], ()))
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    client.session, client.timestamp = TODAY, NOW.isoformat()
    with check._planning_connection("planning") as conn:
        conn.execute("CREATE TABLE stocker_rebuild.rc1_publication "
                     "(session date, account uuid, request_id text, plan_digest text)")
        conn.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,%s)",
                     (CLOSE, MANDATE.shadow, "a" * 64, "b" * 64))
    account = rc1_targets.Account(account=client.account_id, session=str(TODAY), cash=str(client.cash),
                                  prior_equity="2000", assets=client.assets, quotes={},
                                  balances={s: str(q) for s, q in client.held.items()})
    legs = [dict(symbol="BIL", starting_shares="9", shares="1", retain="8", asset_id=str(client.assets["BIL"])),
            dict(symbol="A", starting_shares="8.8", notional="100", asset_id=str(client.assets["A"]))]
    proposal = dict(account=account.model_dump(mode="json"), session=str(TODAY), exposure="0.55",
                    request_id="c" * 64, plan_digest="d" * 64, legs=[] if quiet else legs)
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(check, "_read", lambda *args: saved)

    def build(dsn, close, source, *, shadow_account):
        assert (dsn, close, source, shadow_account) == ("planning", OPEN, client, MANDATE.shadow)
        return account, saved["request_id"]

    def run(mandate=MANDATE, authorize=None):
        return auto.opening(db, client, "planning", mandate, authorize or (lambda _: mandate), build)
    return client, run


@pytest.mark.parametrize("quiet", [False, True])
def test_one_continuation_only(monkeypatch, journal, quiet):
    client, run = continuation(journal, monkeypatch, quiet=quiet)
    assert run() == dict(status="verified", opening=str(TODAY), filled=0 if quiet else 2)
    assert run() == dict(status="existing")
    assert len(client.accepted) == (0 if quiet else 4)


@pytest.mark.parametrize("reason", ["RC1_AUTOMATION_HELD", "PAPER_MARKET_WINDOW_ELAPSED"])
def test_new_quiet_receipt_requires_authority_and_time_at_commit(monkeypatch, journal, reason):
    client, run = continuation(journal, monkeypatch, quiet=True)

    def authorize(db):
        staged = db.execute(f"SELECT 1 FROM {execution.PREFLIGHT} WHERE target_session=%s", (TODAY,)).fetchone()
        if staged:
            if reason == "RC1_AUTOMATION_HELD":
                return None
            # The wall clock still looks current. Only the original monotonic deadline has passed.
            monkeypatch.setattr(auto.paper_orders, "monotonic", lambda: float("inf"))
        return MANDATE

    outcome = run(authorize=authorize)
    assert outcome["status"] == "blocked" and outcome["reason"] == reason
    assert journal.execute(f"SELECT target_session FROM {execution.PREFLIGHT}").fetchall() == [(OPEN,)]
    assert journal.execute(f"SELECT rc1_verified_at FROM {auto.coord.APPROVALS} "
                           "WHERE target_session=%s", (TODAY,)).fetchone() == (None,)
    assert not client.accepted


def test_first_opening_and_existing_manual_approval_require_operator(monkeypatch, journal):
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    client = Mock(account_id=MANDATE.paper)
    with pytest.raises(PaperReadBlocked, match="SUPERVISED_START"):
        auto.opening(journal, client, "planning", MANDATE, lambda _: MANDATE, None)
    client, _ = setup(monkeypatch, journal)
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    with pytest.raises(PaperReadBlocked, match="VERIFICATION_REQUIRED"):
        auto.opening(journal, client, "planning", MANDATE, lambda _: MANDATE, None)
    assert not client.accepted


@pytest.mark.parametrize("fault", ["early", "late", "expired", "paper", "shadow", "bill", "activity",
                                   "history", "quiet", "cash", "revoked"])
def test_refuse_unproven_continuation(journal, monkeypatch, fault):
    client, run = continuation(journal, monkeypatch, quiet=fault == "quiet")
    authority = MANDATE
    if fault in ("early", "late"):
        monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW.replace(minute=30 if fault == "early" else 45))
    if fault == "expired":
        authority = replace(MANDATE, last=OPEN)
    if fault in ("paper", "shadow", "bill"):
        authority = replace(MANDATE, **{fault: UUID(int=17)})
    if fault == "cash":
        client.cash += 1
    if fault == "quiet":
        journal.execute(f"DELETE FROM {execution.PREFLIGHT}")
    if fault == "activity":
        snapshot = replace(client.snapshot(), activity=(object(),))
        monkeypatch.setattr(client, "snapshot", lambda: snapshot)
    if fault == "history":
        monkeypatch.setattr(v3_broker, "activity_history", lambda *_: ([], ()))
    revoke = Mock(side_effect=[MANDATE, None]) if fault == "revoked" else None
    with pytest.raises(PaperReadBlocked):
        run(authority, revoke)
    assert len(client.accepted) == (0 if fault == "quiet" else 2)


@pytest.mark.parametrize("after_claim", [False, True])
def test_revocation_at_second_leg_stops_submission(journal, monkeypatch, after_claim):
    client, run = continuation(journal, monkeypatch)

    def authorize(db):
        count, = db.execute(f"SELECT count(*) FROM {auto.coord.CLAIMS}").fetchone()
        if len(client.accepted) < 3 or after_claim and count < 4:
            return MANDATE

    result = run(authorize=authorize)
    assert result["status"] == "blocked"
    assert result["reason"] == "RC1_AUTOMATION_HELD" and len(client.accepted) == 3
    assert journal.execute(f"SELECT count(*) FROM {auto.coord.CLAIMS}").fetchone() == (3,)
    assert journal.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (3 + after_claim,)
    with pytest.raises(PaperReadBlocked):
        run()
    assert len(client.accepted) == 3


def test_revoked_during_review_does_not_save(journal, monkeypatch):
    client, run = continuation(journal, monkeypatch)
    authority = Mock(side_effect=[MANDATE, MANDATE, None])
    with pytest.raises(PaperReadBlocked):
        run(authorize=authority)
    assert not auto.coord.find_session_approval(journal, client.account_id, TODAY)
    assert len(client.accepted) == 2


def unused_approval(journal, monkeypatch):
    from test_rc1_handoff import Broker
    client = Broker(CLOSE, {"BIL": MANDATE.bill})
    account = rc1_targets.Account(account=client.account_id, session=str(CLOSE), cash="20",
                                  prior_equity="20", assets=client.assets, quotes={}, balances={})
    proposal = dict(account=account.model_dump(mode="json"), session=str(CLOSE), exposure="0",
                    request_id="e" * 64, plan_digest="f" * 64, legs=[])
    saved = rc1_preview._compile(proposal, bind_account=False).saved
    monkeypatch.setattr(check, "_read", lambda *args: saved)
    monkeypatch.setattr(check, "_observe", lambda *args: None)
    auto.rc1_approval.approve(journal, client, "planning", date(2026, 12, 7), account, saved["request_id"])


def test_unused_older_approval_does_not_block_new_supervised_baseline(journal, monkeypatch):
    unused_approval(journal, monkeypatch)
    client, run = continuation(journal, monkeypatch)
    assert run()["status"] == "verified"


def test_crash_after_acceptance_never_replays(journal, monkeypatch):
    client, run = continuation(journal, monkeypatch)
    client.interrupt = 3
    with pytest.raises(SystemExit):
        run()
    with pytest.raises(PaperReadBlocked, match="UNRESOLVED_INTENT"):
        run()
    assert len(client.accepted) == 3
