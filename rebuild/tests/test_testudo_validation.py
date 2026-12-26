"""Exercise the read-only adapter with an offline broker and disposable PostgreSQL."""

from datetime import datetime
from decimal import Decimal as D
from uuid import UUID

import psycopg
import pytest

from stocker_batch import disputes, execution, paper_coordination, postgres, rc1_approval, v3_broker
from stocker_batch import testudo_execution as sizing, testudo_validation as checks
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from test_rc1_approval import journal
from test_testudo_account import PIN, client, record
from test_testudo_execution import inputs


def args_for_opening(**options):
    args = inputs(**options)
    for key in ("prior_exposure", "buying_power", "multiplier"):
        del args[key]
    return dict(args, expected_bill=args["marks"]["BIL"].asset_id)


@pytest.fixture
def first(journal, monkeypatch):
    args = args_for_opening(initial=True)
    account = args["account"]
    reader = PaperClient("unused", "unused", account.account)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat("2026-11-27T14:35:00+00:00")

    monkeypatch.setattr(v3_broker, "datetime", Clock)
    responses = {
        "/v2/account": dict(id=str(account.account), cash="10000", equity="10000", last_equity="10000",
                            multiplier="1", buying_power="10000", currency="USD", status="ACTIVE",
                            account_blocked=False, trading_blocked=False, trade_suspended_by_user=False),
        "/v2/positions": [], "/v2/orders?status=open&limit=500": [],
        "/v2/account/activities?date=2026-11-27&page_size=100": [],
        "/v2/clock": dict(timestamp=Clock.now().isoformat()),
    }
    for name, uid in account.assets.items():
        responses["/v2/assets/" + name] = dict(id=str(uid), symbol=name, tradable=True,
                                              fractionable=True, status="active", **{"class": "us_equity"})

    def get(path):
        assert journal.execute("SHOW transaction_read_only").fetchone() == ("on",)
        return responses[path]

    monkeypatch.setattr(reader, "request", get)
    return reader, args, responses


def test_empty_verified_account_end_to_end_no_approval_or_order(first, journal):
    reader, args, responses = first
    result = checks.validate(journal, reader, **args)
    assert result.proposal.plan.buys == dict(DDD=275, AAA=550, BBB=1100, BIL=4500)
    assert result.funded.buys == dict(DDD=274, AAA=549, BBB=1099, BIL=4499)
    assert str(reader.account_id) not in repr(result)
    assert result == checks.validate(journal, reader, **args)
    responses["/v2/account"]["multiplier"] = "4"
    responses["/v2/account"]["buying_power"] = "40000"
    with pytest.raises(PaperReadBlocked):
        checks.validate(journal, reader, **args)
    for table in (paper_coordination.APPROVALS, paper_coordination.CLAIMS, execution.INTENTS,
                  execution.PREFLIGHT, execution.PAPER_ACCOUNT, postgres.TABLE):
        assert not journal.execute(f"SELECT FROM {table}").fetchall()


def test_late_evidence_and_exhausted_budget_release_locks(first, journal, disposable_database, monkeypatch):
    reader, args, _ = first
    now = [0]
    monkeypatch.setattr(checks, "monotonic", lambda: now[0])
    get = reader.request

    def slow(path):
        now[0] = 121
        return get(path)

    monkeypatch.setattr(reader, "request", slow)
    with pytest.raises(PaperReadBlocked, match="TESTUDO_VALIDATION_UNAVAILABLE"):
        checks.validate(journal, reader, **args)
    assert reader.opening_budget is None
    with psycopg.connect(disposable_database) as other:
        assert other.execute("SELECT pg_try_advisory_xact_lock(%s,%s)", execution.ACCOUNT_LOCK).fetchone()[0]
    with checks._bounded(reader):
        reader.opening_budget.charge()
        now[0] += 111
        with pytest.raises(PaperReadBlocked, match="TESTUDO_VALIDATION_UNAVAILABLE"):
            reader.opening_budget.charge()
    assert reader.opening_budget is None


def test_exclusive_table_lock_refuses_validation_and_releases_account_lock(
        first, journal, disposable_database, monkeypatch):
    reader, args, _ = first
    monkeypatch.setattr(reader, "request", lambda *_: pytest.fail("unexpected broker read"))
    journal.execute("SET lock_timeout='0'")
    journal.execute("SET statement_timeout='3s'")
    with psycopg.connect(disposable_database) as other:
        # The order table is read only AFTER the account and dispute locks.
        other.execute(f"LOCK TABLE {execution.INTENTS} IN ACCESS EXCLUSIVE MODE")
        with pytest.raises(PaperReadBlocked, match="TESTUDO_VALIDATION_UNAVAILABLE") as blocked:
            checks.validate(journal, reader, **args)
        assert isinstance(blocked.value.__context__, psycopg.errors.LockNotAvailable)
        assert reader.opening_budget is None and journal.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        for key in (execution.ACCOUNT_LOCK, disputes.LOCAL_REPORT_LOCK, disputes.REVIEW_LOCK):
            assert other.execute("SELECT pg_try_advisory_xact_lock(%s,%s)", key).fetchone()[0]
        assert journal.execute("SHOW lock_timeout").fetchone() == ("0",)
        assert journal.execute("SHOW statement_timeout").fetchone() == ("3s",)


def test_validation_timeout_settings_are_local_and_preserve_stricter_limits(first, journal):
    reader, args, _ = first
    for setting, expected in (("0", ("1s", "10s")), ("250ms", ("250ms", "250ms"))):
        journal.execute("SELECT set_config('lock_timeout', %s, false), set_config('statement_timeout', %s, false)",
                        (setting, setting))
        query = "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
        with checks._guard(journal, reader, args["expected_account"], args["expected_bill"]):
            assert journal.execute(query).fetchone() == expected
        assert journal.execute(query).fetchone() == (setting, setting)


def test_unavailable_or_shared_journal_is_refused_before_reads(first, journal, disposable_database, monkeypatch):
    reader, args, _ = first
    monkeypatch.setattr(reader, "request", lambda *_: pytest.fail("unexpected broker read"))

    def blocked(**changes):
        with pytest.raises(PaperReadBlocked, match="TESTUDO_VALIDATION_UNAVAILABLE"):
            checks.validate(journal, reader, **(args | changes))

    blocked(expected_account=UUID(int=101))
    with journal.transaction():
        blocked()
    for key in (execution.ACCOUNT_LOCK, disputes.LOCAL_REPORT_LOCK, disputes.REVIEW_LOCK):
        with psycopg.connect(disposable_database) as other:
            other.execute("SELECT pg_advisory_xact_lock(%s, %s)", key)
            blocked()
    journal.execute(f"INSERT INTO {execution.PAPER_ACCOUNT} (account_id) VALUES (%s)", (UUID(int=102),))
    blocked()
    journal.execute(f"DELETE FROM {execution.PAPER_ACCOUNT}")
    journal.execute("CREATE SCHEMA testudo_research")
    blocked()


def read_only(client):
    reader = PaperClient("unused", "unused", client.account_id)
    reader.account = client.account

    def get(path):
        assert path.startswith("/v2/assets/")
        return client.request(path)

    reader.request = get
    return reader


def test_verified_continuation_does_not_spend_anticipated_sales(journal, client, monkeypatch):
    args = args_for_opening()
    account = args["account"].model_copy(update={"account": client.account_id})
    client.session = account.price_session
    client.timestamp = f"{client.session}T09:32:00-05:00"
    client.cash, client.last_equity = account.cash, str(account.prior_equity)
    client.assets, client.held = account.assets.copy(), account.balances.copy()
    prior = account.model_copy(update=dict(session=client.session, price_session=None, quotes={}))
    proof = record(journal, client, monkeypatch, account=prior)
    client.session = account.session
    receipt = checks.Receipt(proof["approval_id"], proof["expected_digest"])
    args.update(account=account, expected_account=client.account_id)
    result = checks.validate(journal, read_only(client), previous=receipt, **args)
    assert result.proposal.plan.exits == dict(CCC=10) and result.proposal.plan.buys == dict(DDD=33)
    assert result.funded is None and not client.accepted
    with pytest.raises(PaperReadBlocked):
        checks.validate(journal, read_only(client), **args)


@pytest.mark.parametrize("band, expected", [(True, {"B": 719}), (False, {"BIL": 499})])
def test_only_verified_posted_receipts_release_funding(journal, client, monkeypatch, band, expected):
    # The fixture represents an earlier sale in a disposable journal with a fake broker.
    if band:
        client.held["B"] = D(1)
    proof = record(journal, client, monkeypatch, band=band, mixed=not band)
    actual = rc1_approval.load(journal, client.account_id, client.session, proof["approval_id"])
    prior = sizing.Proposal(postgres.canonical_json(actual.saved["proposal"]))
    receipt = checks.Receipt(proof["approval_id"], proof["expected_digest"])
    reader = read_only(client)
    accepted = client.accepted.copy()
    assert checks.posted(journal, reader, prior, receipt=receipt, **PIN).buys == expected
    with pytest.raises(PaperReadBlocked):
        checks.posted(journal, reader, prior, receipt=checks.Receipt(receipt.approval_id, "0" * 64), **PIN)
    client.cash -= 1
    with pytest.raises(PaperReadBlocked):
        checks.posted(journal, reader, prior, receipt=receipt, **PIN)
    assert client.accepted == accepted
