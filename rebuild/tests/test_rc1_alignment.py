"""No broker transport. Synthetic supervised openings and two offline journals."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
import json
from types import SimpleNamespace
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, rc1_alignment, rc1_operations, rc1_supervised
from stocker_batch.rc1_alignment_values import Incomplete, Opening, measure
from stocker_batch.rc1_targets import Account
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_database import build
from test_rc1_paper_state import publication
from test_rc1_reviewed_resolution import review
from test_rc1_supervised import setup


def sample(*, price="100", before=None, held=None, cash="1000", earlier="1000",
           buys="100", permitted="100", withheld=False, omitted=False, resize=False):
    assets = {"A": UUID(int=7), "BIL": UUID(int=8)}
    account = Account(account=UUID(int=9), session=str(OPEN), cash=earlier, prior_equity="1000",
                      assets=assets, balances=before or {}, quotes={"A": price, "BIL": "100"})
    leg = dict(symbol="A", starting_shares="0", notional=buys)
    policy = dict(omitted={"A": str(assets["A"])} if omitted or withheld else {},
                  withheld=[dict(leg=leg)] if withheld else [])
    proposal = dict(exposure="1", legs=[leg] if buys and not withheld else [], issuer_admission=policy)
    allowed = {"A": dict(leg, notional=permitted)} if proposal["legs"] else {}
    return Opening(account, account.quotes, proposal, allowed, D(cash), held or {}, False, resize)


def test_issuer_exclusion_survives_a_quiet_session_and_a_later_resize_leaves_wealth_gap():
    first, previous = measure(sample(withheld=True), None)
    assert first["stocks"]["usd"] == {"intended": "100", "permitted": "0", "achieved": "0"}
    assert first["stocks"]["gap_pp"] == "-10"
    assert first["positions"][-1]["gap_usd"] == "100"
    assert first["positions"][0]["reason"] == "issuer exclusion"
    assert first["gap_sessions"] == 1 and first["wealth_gap_usd"] == "0"
    quiet = sample(buys=None, omitted=True, price="110")
    second, previous = measure(quiet, previous)
    assert second["stocks"]["gap_usd"] == "-110"
    assert second["positions"][-1]["gap_usd"] == "100"
    assert second["equity_usd"] == dict(intended="1010", permitted="1000", achieved="1000")
    assert second["gap_sessions"] == 2 and second["wealth_gap_usd"] == "-10"
    with pytest.raises(Incomplete, match="OMISSION_BASIS_UNKNOWN"):
        measure(quiet, None)
    # A new allocation acquires one share at today's price. No older trade is replayed.
    last, _ = measure(sample(price="110", buys="110", permitted="110", cash="890",
                             held={"A": D(1)}, resize=True), previous)
    assert last["status"] == "aligned" and last["sessions_to_alignment"] == 2
    assert last["wealth_gap_usd"] == "-10"


def test_reference_prices_preserve_funding_and_execution_differences():
    first = sample(permitted="80", cash="920", held={"A": D(".79")})
    item, prev = measure(first, None)
    stock = item["positions"][0]
    assert stock["usd"] == {"intended": "100", "permitted": "80", "achieved": "79"}
    assert stock["reason"] == "funding limit" and item["wealth_gap_usd"] == "-1"
    quiet = sample(buys=None, price="120", before={"A": ".79"}, held=first.balances, earlier="920", cash="920")
    next_day, _ = measure(quiet, prev)
    assert next_day["stocks"]["gap_usd"] == "-25.2" and next_day["wealth_gap_usd"] == "-5.2"
    with pytest.raises(Incomplete, match="ACCOUNT_CONTINUITY_UNKNOWN"):
        measure(replace(quiet, account=quiet.account.model_copy(update={"cash": D("919")})), prev)
    assert measure(replace(first, reviewed_cash=True), None)[0]["wealth_gap_usd"] is None
    dust = sample(cash="900", held={"A": D(".999999999")})
    item, _ = measure(dust, None)
    assert item["status"] == "aligned" and item["stocks"]["gap_usd"] == "-0.0000001"


def test_missing_journals_never_use_connection_defaults():
    assert rc1_alignment.report("", "", OPEN, OPEN)["status"] == "blocked"


def test_opening_cash_is_already_posted_and_ends_wealth_attribution():
    _, previous = measure(sample(buys=None), None)
    opening = sample(buys=None, earlier="1001", cash="1001")
    opening.proposal["account"] = dict(cash_review=dict(previous_cash="1000"))
    row, previous = measure(replace(opening, reviewed_cash=True), previous)
    assert row["status"] == "aligned" and row["wealth_gap_usd"] is None
    assert row["positions"][-1]["usd"] == dict(intended="1001", permitted="1001", achieved="1001")
    assert measure(sample(buys=None, earlier="1001", cash="1001"), previous)[0]["wealth_gap_usd"] is None


def test_complete_resize_uses_frozen_approval_marks_and_rejects_an_extra_identity():
    account = sample().account
    plan = dict(action_tickers={"asset": "A"}, resize_snapshot="frozen")
    assert rc1_alignment._prices(None, account, plan, {}, None) == (account.quotes, "approval")
    with pytest.raises(Incomplete, match="ASSET_SCOPE_MISMATCH"):
        rc1_alignment._prices(None, account, plan | {"action_tickers": {"asset": "Z"}}, {}, None)


def captured_prices(monkeypatch, db):
    from stocker_batch import rc1_daily

    def verify(connection, root, day, *, expected):
        assert day == OPEN and expected == bytes(32) and connection.read_only
        quote = SimpleNamespace(raw_open=D("100"), bars=[SimpleNamespace(volume=100)])
        return SimpleNamespace(equities={"A": quote, "BIL": quote}), None

    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", "/private/captures")
    monkeypatch.setattr(rc1_daily, "verify_day", verify)
    db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET input_digest=%s", (bytes(32),))


def test_verified_opening_missing_date_unknown_and_damaged_evidence(
        monkeypatch, journal, disposable_database, disposable_databases):
    client, digest = setup(monkeypatch, journal)
    source = disposable_databases()
    shadow = UUID(int=12)
    plan = dict(source="historical", action_account=str(shadow), action_tickers={"asset": "A"},
                shadow_book=dict(holdings=[]), close_session=str(CLOSE),
                target_core_exposure="0.55", resize_snapshot=None)

    def approved(db, day, request, decision):
        assert db.read_only and day == OPEN and request == "a" * 64 and decision == "b" * 64
        return plan

    monkeypatch.setattr(rc1_alignment.v3_cycle, "approved", approved)

    def snapshot():
        return rc1_alignment.report(disposable_database, source, OPEN, OPEN)["sessions"][0]

    with psycopg.connect(source, autocommit=True) as db:
        build(db, "planning")
        publication(db, shadow)
        assert snapshot()["reason"] == "OPENING_UNVERIFIED"
        client.interrupt = 1
        with pytest.raises(SystemExit):
            rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
        assert snapshot()["reason"] == "ORDER_UNKNOWN"
        assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
        assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
        assert snapshot()["reason"] == "OPENING_MARKS_MISSING"
        db.execute("""INSERT INTO stocker_rebuild.rc1_rehearsal
                       (session, account, review, request_id, plan_digest, quotes) VALUES (%s,%s,%s,%s,%s,%s)""",
                   (OPEN, shadow, b"review", "a" * 64, "b" * 64, Jsonb({"asset": "100", "BIL": "100"})))
        assert snapshot()["reason"] == "OPENING_MARKS_UNPROVEN"
        captured_prices(monkeypatch, db)
        item = snapshot()
        assert item == snapshot() and item["status"] == "aligned"
        assert item["controller_percent"] == "55" and item["stocks"]["percent"]["achieved"] == "44"
        assert item["positions"][1]["usd"]["achieved"] == "900"
        assert item["positions"][-1]["usd"]["achieved"] == "220"
        assert str(client.account_id) not in json.dumps(item) and digest not in json.dumps(item)
        result = rc1_alignment.report(disposable_database, source, OPEN, date(2026, 12, 10))
        assert result["status"] == "incomplete" and result["sessions"][1]["reason"] == "APPROVAL_MISSING"
        restarted = rc1_alignment.report(disposable_database, source, CLOSE, OPEN)["sessions"][1]
        assert restarted["basis"] == "restarted" and restarted["wealth_gap_usd"] is None
        assert restarted["sessions_to_alignment"] is None
        page, ok = rc1_operations.render(disposable_database, OPEN, alignment_from=OPEN, planning_dsn=source)
        assert ok and "Opening alignment" in page and "44.000%" in page and str(client.account_id) not in page
        for key in ("asset", "BIL"):
            db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET quotes=%s",
                       (Jsonb({"asset": "100", "BIL": "100"} | {key: "110"}),))
            assert snapshot()["reason"] == "OPENING_MARKS_MISMATCH"
        db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET quotes=%s", (Jsonb({"asset": "100", "BIL": "100"}),))
        assert snapshot()["status"] == "aligned"
        db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET plan_digest='different'")
        assert snapshot()["reason"] == "OPENING_MARKS_MISMATCH"
        db.execute("UPDATE stocker_rebuild.rc1_publication SET plan_digest='different'")
        assert snapshot()["reason"] == "PUBLICATION_MISMATCH"
        assert len(client.accepted) == 2
        assert journal.execute(f"SELECT count(*) FROM {execution.INTENTS}").fetchone() == (2,)


def test_reviewed_sale_and_unattempted_bill_remain_visible(
        monkeypatch, journal, disposable_database, disposable_databases):
    client, digest = setup(monkeypatch, journal)
    client.interrupt = 1
    with pytest.raises(SystemExit):
        rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")
    assert rc1_supervised.run(journal, client, "recover", OPEN, digest)["status"] == "reconciled"
    _, resolve = review(monkeypatch, journal, client, digest)
    assert resolve(unattempted=["BIL"])["status"] == "resolved"

    source = disposable_databases()
    shadow = UUID(int=12)
    monkeypatch.setattr(rc1_alignment.v3_cycle, "approved", lambda *args: dict(
        source="historical", action_account=str(shadow), action_tickers={"asset": "A"},
        close_session=str(CLOSE), target_core_exposure="0.55", resize_snapshot=None, shadow_book=dict(holdings=[])))
    with psycopg.connect(source, autocommit=True) as db:
        build(db, "planning")
        publication(db, shadow)
        db.execute("""INSERT INTO stocker_rebuild.rc1_rehearsal
                       (session, account, review, request_id, plan_digest, quotes) VALUES (%s,%s,%s,%s,%s,%s)""",
                   (OPEN, shadow, b"review", "a" * 64, "b" * 64, Jsonb({"asset": "100", "BIL": "100"})))
        captured_prices(monkeypatch, db)
    item, = rc1_alignment.report(disposable_database, source, OPEN, OPEN)["sessions"]
    assert item["unattempted"] == ["BIL"] and item["gap_sessions"] == 1
    bill, cash = item["positions"][-2:]
    assert bill["gap_usd"] == "-900" and bill["gap_pp"] == "-45"
    assert cash["gap_usd"] == "900" and len(client.accepted) == 1
