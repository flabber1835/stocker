"""A regulatory debit belongs to the first opening that observes it."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import json

import pytest

from stocker_batch import paper_morning, rc1_approval, rc1_auto_open as auto, rc1_paper_check as check
from stocker_batch import rc1_paper_inputs, rc1_preview, rc1_resolution, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_auto_open import MANDATE, NOW, TODAY, continuation

FRIDAY = TODAY + timedelta(days=1)
SATURDAY = FRIDAY + timedelta(days=1)
MONDAY = FRIDAY + timedelta(days=3)


def fee(kind, amount="-0.01", *, trade=OPEN, posted=TODAY):
    return dict(id=f"{posted}-{kind}", activity_type="FEE", activity_sub_type=kind,
                status="executed", currency="USD", date=str(trade), created_at=f"{posted}T05:15:00Z",
                net_amount=amount, description="Regulatory fee")


def scenario(db, monkeypatch, *, quiet=False):
    # Keep the fixture's verified journal, then exercise the real activity reader
    # and account checks on all subsequent openings.
    with monkeypatch.context() as seed:
        client, _ = continuation(db, seed, quiet=quiet)
        history = {OPEN: [json.loads(a.content) for a in v3_broker.activity_history(client, OPEN)[1]]}
    original = client.request

    def request(path, **kwargs):
        if path.startswith("/v2/account/activities?date="):
            day = date.fromisoformat(path.split("=")[1].split("&")[0])
            fills = client.snapshot().activity if day == client.session else ()
            return history.get(day, []) + [json.loads(a.content) for a in fills]
        if path == "/v2/positions":
            return [dict(symbol=s, asset_id=str(client.assets[s]), side="long", qty=str(q))
                    for s, q in client.held.items()]
        return original(path, **kwargs)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return paper_morning.utcnow().astimezone(tz)

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(v3_broker, "datetime", Clock)

    def run(day, *, side=None):
        now = NOW + (day - TODAY)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: now)
        if client.session != day:
            history.setdefault(client.session, []).extend(json.loads(a.content) for a in client.snapshot().activity)
        client.session, client.timestamp = day, now.isoformat()
        mandate = replace(MANDATE, first=day, last=day)

        def build(dsn, close, source, *, shadow_account, cash_review=None):
            assert (dsn, source, shadow_account) == ("planning", client, mandate.shadow)
            opened = auto.closing_calendar(day).session_open(day).to_pydatetime()
            equity, cash, positions = rc1_paper_inputs._observe(source, day, opened, False, cash_review=cash_review)
            account = rc1_targets.Account(
                account=client.account_id, session=str(day), cash=str(cash), prior_equity=str(equity),
                assets=client.assets, balances={s: str(q) for s, (_, q) in positions.items()}, quotes={},
                cash_review=cash_review)
            legs = []
            if side == "buy":
                legs.append(dict(symbol="A", starting_shares="8.8", notional="100", asset_id=str(client.assets["A"])))
            elif side == "sell":
                legs.append(dict(symbol="BIL", starting_shares="9", shares="1", retain="8",
                                 asset_id=str(client.assets["BIL"])))
            proposal = dict(account=account.model_dump(mode="json"), session=str(day), exposure="0.55",
                            request_id=f"{close.toordinal():064x}", plan_digest=f"{day.toordinal():064x}", legs=legs)
            saved = rc1_preview._compile(proposal, bind_account=False).saved
            monkeypatch.setattr(check, "_read", lambda *args: saved)
            with check._planning_connection(dsn) as conn:
                conn.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,%s)",
                             (close, shadow_account, proposal["request_id"], proposal["plan_digest"]))
            return account, saved["request_id"]

        result = auto.opening(db, client, "planning", mandate, lambda _: mandate, build)
        assert result == dict(status="verified", opening=str(day), filled=int(side is not None))
        key = auto.coord.find_session_approval(db, client.account_id, day).approval_id
        selected = rc1_approval.load(db, client.account_id, day, key)
        assert rc1_resolution.closing(db, selected, key) == (client.cash, client.held)
        return selected.saved

    return client, history, run


def test_fees_consumed_once_across_verified_openings(journal, monkeypatch):
    client, history, run = scenario(journal, monkeypatch)
    prior = f"SELECT * FROM {auto.coord.APPROVALS} WHERE target_session=%s"
    initial = journal.execute(prior, (OPEN,)).fetchone()
    history[TODAY] = [fee("REG", "-0.33"), fee("CAT")]
    client.cash -= Decimal("0.34")
    saved = run(TODAY)
    account = rc1_targets.Account.model_validate(saved["proposal"]["account"])
    assert account.cash_review.previous_cash == Decimal(220)
    assert not account.cash_review.links and len(account.cash_review.fees) == 2
    assert account.cash == Decimal("219.66")
    assert rc1_supervised.run(journal, client, "verify", TODAY, saved["preview_digest"])["status"] == "verified"
    following = run(FRIDAY)["proposal"]["account"]
    assert "cash_review" not in following and Decimal(following["cash"]) == account.cash
    assert journal.execute(prior, (OPEN,)).fetchone() == initial
    assert len(client.accepted) == 2


@pytest.mark.parametrize("fault", ["same_total", "reused_id"])
def test_following_opening_requires_the_original_distinct_fees(journal, monkeypatch, fault):
    client, history, run = scenario(journal, monkeypatch)
    history[TODAY] = [fee("REG", "-0.33"), fee("CAT")]
    client.cash -= Decimal("0.34")
    run(TODAY, side="sell")
    if fault == "same_total":
        history[TODAY] = [fee("REG", "-0.32"), fee("CAT", "-0.02")]
    else:
        history[FRIDAY] = [dict(fee("CAT", trade=TODAY, posted=FRIDAY), id=history[TODAY][1]["id"])]
        client.cash -= Decimal("0.01")
    with pytest.raises(PaperReadBlocked):
        run(FRIDAY)
    assert not auto.coord.find_session_approval(journal, client.account_id, FRIDAY)
    assert len(client.accepted) == 3


@pytest.mark.parametrize("fault", ["cash", "unsupported", "missing_fill", "no_fills", "extra"])
def test_unproven_fees_never_approve(journal, monkeypatch, fault):
    client, history, run = scenario(journal, monkeypatch, quiet=fault == "no_fills")
    history[TODAY] = [fee("OTHER" if fault == "unsupported" else "CAT")]
    client.cash -= Decimal("0.02" if fault == "cash" else "0.01")
    if fault == "missing_fill":
        history[OPEN].pop()
    if fault == "extra":
        history[TODAY].append(dict(id="extra", activity_type="DIV", date=str(TODAY), net_amount="1"))
    with pytest.raises(PaperReadBlocked):
        run(TODAY)
    assert not auto.coord.find_session_approval(journal, client.account_id, TODAY)
    assert len(client.accepted) == (0 if fault == "no_fills" else 2)


@pytest.mark.parametrize("kind", ["REG", "TAF", "CAT"])
def test_only_cat_can_follow_a_buy_without_a_sale(journal, monkeypatch, kind):
    client, history, run = scenario(journal, monkeypatch)
    run(TODAY, side="buy")
    history[FRIDAY] = [fee(kind, trade=TODAY, posted=FRIDAY)]
    client.cash -= Decimal("0.01")
    if kind == "CAT":
        assert run(FRIDAY)["proposal"]["account"]["cash_review"]["fees"]
    else:
        with pytest.raises(PaperReadBlocked):
            run(FRIDAY)
        assert not auto.coord.find_session_approval(journal, client.account_id, FRIDAY)
    assert len(client.accepted) == 3


@pytest.mark.parametrize("check_at", ["verification", "continuation"])
def test_weekend_fee_rechecked_even_when_the_opening_date_is_quiet(journal, monkeypatch, check_at):
    client, history, run = scenario(journal, monkeypatch)
    run(TODAY)
    run(FRIDAY, side="sell")
    history[SATURDAY] = [fee("TAF", trade=FRIDAY, posted=SATURDAY)]
    client.cash -= Decimal("0.01")
    saved = run(MONDAY)
    assert saved["proposal"]["account"]["cash_review"]["fees"]
    history[SATURDAY][0]["description"] = "changed after verification"
    if check_at == "verification":
        with pytest.raises(PaperReadBlocked):
            rc1_supervised.run(journal, client, "verify", MONDAY, saved["preview_digest"])
        assert rc1_approval.pending(journal) == [MONDAY]
    else:
        tuesday = MONDAY + timedelta(days=1)
        with pytest.raises(PaperReadBlocked):
            run(tuesday)
        assert not auto.coord.find_session_approval(journal, client.account_id, tuesday)
    assert len(client.accepted) == 3
