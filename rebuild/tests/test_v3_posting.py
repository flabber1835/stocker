from datetime import date
from decimal import Decimal as D
from uuid import UUID

import psycopg
import pytest

from stocker_batch import execution, v3_cycle, v3_posting
from stocker_batch.planning import PlanningRefused
from test_v3_feed import CASH, ID, feed, listing
from test_v3_history import formation, initialize, mark
from v3_cycle_case import encode, signals

ACCOUNT = str(UUID(int=1000))


class Cycle:
    def __init__(self, db, dsn):
        self.db, self.dsn = db, dsn
        initialize(db)
        data = formation() | {"action_account": ACCOUNT}
        self.securities = data["market"]["securities"]
        db.execute("INSERT INTO stocker_sim.cash (balance) VALUES (50000)")
        db.cursor().executemany("INSERT INTO stocker_sim.quotes VALUES (%s,100)", [(n,) for n in self.securities])
        self.result = v3_cycle.project(db, encode(data))
        mark(db, self.result)

    @property
    def day(self):
        return date.fromisoformat(self.result["plan"]["target_session"])

    def directory(self):
        return {sid: listing(self.day, ticker=sid, issuer_id=self.securities[sid]["issuer_id"],
                             asset_id=UUID(int=int(sid[1:])+1), cusip=sid.zfill(9))
                for sid in self.result["plan"]["action_tickers"]}

    def stage(self, market, receipts=(), directory=None, **kwargs):
        return v3_posting.prepare(self.db, market, self.day, self.result["request_id"], self.result["plan_digest"],
                                  self.directory() if directory is None else directory, receipts, **kwargs)

    def open(self):
        return execution.run_simulated_open(self.dsn, self.day, v3_digest=self.result["plan_digest"])

    def advance(self, events=(), *, signal_closes=None):
        inputs = dict(session=str(self.day), securities=self.securities,
                      signals={s: "100" for s in self.securities}, events=[e.model_dump(mode="json") for e in events],
                      quotes={s: dict(raw_open="100", signal_open="100") for s in self.securities})
        if signal_closes:
            inputs["signals"].update(signal_closes)
        self.result = v3_cycle.project(self.db, encode(dict(
            source="historical", action_account=ACCOUNT, prior_request_id=self.result["request_id"],
            prior_digest=self.result["plan_digest"], market=inputs, signals=signals(self.day))))

    def cash(self):
        return self.db.execute("SELECT balance FROM stocker_sim.cash").fetchone()[0]


@pytest.fixture
def cycle(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        c = Cycle(db, disposable_database)
        assert c.open()["reason"] == "RC1_ACTION_MISMATCH"
        assert not c.stage(feed())
        assert len(c.open()["orders"]) == 20
        c.advance()
        assert c.cash() == 0
        yield c


def test_claim_uses_account_shares_requires_exact_posting_and_survives_restart(cycle):
    c = cycle
    sid = next(iter(c.directory()))
    assert c.day == date(2026, 7, 22)
    data = dict(CASH, symbol=sid, cusip=c.directory()[sid].cusip, ex_date=str(c.day),
                payable_date="2026-07-23", process_date="2026-07-23")
    market = feed(cash_dividends=[data])
    events = c.stage(market)
    assert c.stage(market) == events and market._get_json.call_count == 1
    assert c.cash() == 0 and c.open()["status"] == "no_trade"
    with pytest.raises(PlanningRefused, match="prepared"):
        c.advance()
    c.advance(events)
    assert c.open()["reason"] == "RC1_ACTION_MISMATCH"
    assert D(c.result["plan"]["shadow_book"]["claims"][0]["amount"]) != D("14.25")
    assert c.db.execute("SELECT amount FROM stocker_sim.claims").fetchall() == [(D("14.25"),)]
    c.stage(feed())
    assert c.open()["status"] == "no_trade" and c.cash() == 0
    c.advance()
    posted = dict(account=ACCOUNT, action_id=ID, activity_id="one", security_id=sid, session=str(c.day),
                  amount="14.25", balance="14.25", status="posted")
    for change in (dict(balance="14"), dict(account=str(UUID(int=77))), dict(amount="11"), dict(security_id="OTHER"),
                   dict(action_id=str(UUID(int=65))), dict(session="2026-07-28")):
        with pytest.raises(PlanningRefused):
            c.stage(feed(), (v3_posting.Posting(**(posted | change)),))
        assert c.cash() == 0
    receipt = v3_posting.Posting(**posted)
    with pytest.raises(PlanningRefused):
        c.stage(feed(), (receipt, receipt))
    assert c.cash() == 0
    market = feed()
    for _ in range(2):
        c.stage(market, (receipt,))
        assert c.cash() == D("14.25")
    assert market._get_json.call_count == 1
    c.open()
    c.advance()
    with pytest.raises(PlanningRefused):
        c.stage(feed(), (receipt.model_copy(update={"session": c.day, "activity_id": "another"}),))
    assert c.cash() == D("14.25")
    # A lost paid marker must not let a later submission repeat the same
    # action even with a new activity ID and a plausible running balance.
    c.db.execute("UPDATE stocker_sim.claims SET activity_id=NULL")
    repeated = receipt.model_copy(update={"session": c.day, "activity_id": "another", "balance": D("28.50")})
    with pytest.raises(PlanningRefused):
        c.stage(feed(), (repeated,))
    assert c.cash() == D("14.25")
    assert not c.db.execute("SELECT 1 FROM stocker_sim.opening_actions WHERE session=%s", (c.day,)).fetchone()

    # Another real entitlement still needs a distinct payment identity.
    other = UUID(int=987)
    next_dividend = dict(data, id=str(other), ex_date=str(c.day), process_date=str(c.day), payable_date=str(c.day))
    another = repeated.model_copy(update={"action_id": other})
    with pytest.raises(PlanningRefused):
        c.stage(feed(cash_dividends=[next_dividend]), (another.model_copy(update={"activity_id": "one"}),))
    assert c.cash() == D("14.25")
    c.db.execute("UPDATE stocker_sim.claims SET activity_id='one'")
    c.stage(feed(cash_dividends=[next_dividend]), (another,))
    assert c.cash() == D("28.50")


def test_directory_must_cover_plan_without_ticker_substitution(cycle):
    c = cycle
    scope = c.directory()
    sid = next(iter(scope))
    market = feed()
    for wrong in ({}, scope | {sid: scope[sid].model_copy(update={"ticker": "WRONG"})}):
        with pytest.raises(PlanningRefused):
            c.stage(market, directory=wrong)
    market._get_json.assert_not_called()
    c.stage(market)
    with pytest.raises(PlanningRefused):
        c.stage(market, directory=scope | {sid: scope[sid].model_copy(update={"asset_id": UUID(int=88)})})
    assert market._get_json.call_count == 1


@pytest.mark.parametrize("gross, paid", [("6.86624553688", "6.87"), ("13.392532868385", "13.39")])
def test_dividend_rounds_once_on_the_account_total_and_pins_actual_cash(cycle, gross, paid):
    c = cycle
    sid, item = next(iter(c.directory().items()))
    row = dict(CASH, symbol=sid, cusip=item.cusip, ex_date=str(c.day), rate=D(gross) / 25,
               payable_date="2026-07-23", process_date="2026-07-23")
    events = c.stage(feed(cash_dividends=[row]))
    assert c.open()["status"] == "no_trade" and c.cash() == 0
    c.advance(events)
    receipt = v3_posting.Posting(status="posted", account=ACCOUNT, action_id=ID, activity_id="div",
                                 security_id=sid, session=str(c.day), amount=paid, balance=paid)
    for delta in ("-0.01", "0.01", "-0.001", "0.001"):
        wrong = D(paid) + D(delta)
        with pytest.raises(PlanningRefused):
            c.stage(feed(), (receipt.model_copy(update=dict(amount=wrong, balance=wrong)),))
    with pytest.raises(PlanningRefused):
        c.stage(feed(), (receipt.model_copy(update={"balance": D(gross)}),))
    assert c.cash() == 0
    market = feed()
    for _ in range(2):
        c.stage(market, (receipt,))
        assert c.cash() == D(paid)
    assert market._get_json.call_count == 1
    assert c.db.execute("SELECT amount, activity_id FROM stocker_sim.claims").fetchall() == [(D(gross), "div")]
    with pytest.raises(PlanningRefused):
        c.stage(feed(), (receipt.model_copy(update=dict(amount=D(gross), balance=D(gross))),))


def test_changed_flag_cannot_enable_rounding_without_typed_opening_evidence(cycle):
    c = cycle
    sid, item = next(iter(c.directory().items()))
    row = dict(CASH, symbol=sid, cusip=item.cusip, ex_date=str(c.day), rate=D(".1001"),
               payable_date="2026-07-23", process_date="2026-07-23")
    events = c.stage(feed(cash_dividends=[row]))
    c.db.execute("""UPDATE stocker_sim.opening_actions
                    SET evidence=evidence #- '{terms,0,acquisition}' WHERE session=%s""", (c.day,))
    c.db.execute("UPDATE stocker_sim.claims SET ordinary_dividend=false")
    assert c.open()["status"] == "no_trade"
    c.advance(events)
    c.db.execute("UPDATE stocker_sim.claims SET ordinary_dividend=true")
    receipt = v3_posting.Posting(status="posted", account=ACCOUNT, action_id=ID, activity_id="div",
                                 security_id=sid, session=str(c.day), amount="2.50", balance="2.50")
    with pytest.raises(PlanningRefused):
        c.stage(feed(), (receipt,))
    assert c.cash() == 0
    assert c.db.execute("SELECT activity_id FROM stocker_sim.claims").fetchall() == [(None,)]
    exact = D("2.5025")
    c.stage(feed(), (receipt.model_copy(update=dict(amount=exact, balance=exact)),))
    assert c.cash() == exact


def test_new_ordinary_dividend_can_round_on_its_ex_date(cycle):
    c = cycle
    sid, item = next(iter(c.directory().items()))
    row = dict(CASH, symbol=sid, cusip=item.cusip, ex_date=str(c.day), rate=D(".1001"),
               payable_date=str(c.day), process_date=str(c.day))
    receipt = v3_posting.Posting(status="posted", account=ACCOUNT, action_id=ID, activity_id="div",
                                 security_id=sid, session=str(c.day), amount="2.50", balance="2.50")
    c.stage(feed(cash_dividends=[row]), (receipt,))
    assert c.cash() == D("2.50")


def test_half_cent_tie_has_no_unique_rounded_payment(cycle):
    c = cycle
    sid, item = next(iter(c.directory().items()))
    row = dict(CASH, symbol=sid, cusip=item.cusip, ex_date=str(c.day), rate=D(".1002"),
               payable_date=str(c.day), process_date=str(c.day))
    for amount in ("2.50", "2.51"):
        receipt = v3_posting.Posting(status="posted", account=ACCOUNT, action_id=ID, activity_id="tie",
                                     security_id=sid, session=str(c.day), amount=amount, balance=amount)
        with pytest.raises(PlanningRefused):
            c.stage(feed(cash_dividends=[row]), (receipt,))
    assert c.cash() == 0
    assert not c.db.execute("SELECT * FROM stocker_sim.claims").fetchall()


def test_prior_identity_or_missing_holding_cannot_silently_drop_a_claim(cycle):
    c = cycle
    rows = c.directory()
    sid = next(iter(rows))
    market = feed()
    rows[sid] = rows[sid].model_copy(update={"cusip": "987654321"})
    with pytest.raises(PlanningRefused):
        c.stage(market, directory=rows)
    c.db.execute("UPDATE stocker_sim.positions SET shares=0 WHERE security_id=%s", (sid,))
    with pytest.raises(PlanningRefused):
        c.stage(market)
    market._get_json.assert_not_called()


def test_independent_distribution_must_agree_before_open_and_remain_pinned(cycle):
    from stocker_batch.v3_feed import DistributionReview

    c = cycle
    listings = c.directory()
    sid = next(iter(listings))
    data = dict(CASH, symbol=sid, cusip=listings[sid].cusip, ex_date=str(c.day),
                payable_date="2026-07-23", process_date="2026-07-23")
    market = feed(cash_dividends=[data])
    review = DistributionReview(reference="review-1", session=str(c.day), listings=listings,
                                ordinary={sid: dict(per_share="0.57", payable="2026-07-23")}, unresolved=())
    quiet = review.model_copy(update={"ordinary": {}})
    for source, bad in (
        (feed(), quiet.model_copy(update={"unresolved": (sid,)})),
        (feed(), review), (market, quiet),
        (market, review.model_copy(update={"listings": {}})),
        (market, review.model_copy(update={"session": date(2026, 7, 21)})),
        (feed(cash_dividends=[dict(data, rate=D("0.58"))]), review),
        (feed(cash_dividends=[dict(data, payable_date="2026-07-24")]), review),
    ):
        with pytest.raises(PlanningRefused, match="distribution"):
            c.stage(source, distributions=bad)
        assert c.open()["reason"] == "RC1_ACTION_MISMATCH"
    assert not c.db.execute("SELECT * FROM stocker_sim.claims").fetchall()
    events = c.stage(market, distributions=review)
    offline = feed()
    assert c.stage(offline, distributions=review) == events
    for different in (None, quiet, review.model_copy(update={"reference": "review-2"})):
        with pytest.raises(PlanningRefused):
            c.stage(offline, distributions=different)
    offline._get_json.assert_not_called()
    assert c.db.execute("SELECT amount FROM stocker_sim.claims").fetchall() == [(D("14.25"),)]
