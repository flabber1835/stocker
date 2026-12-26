"""Restart between offline observations. Real journal, no broker or deployment."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import psycopg
import pytest

from stocker_batch import rc1_opening_cash as cash, testudo_drill as drill
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_testudo_execution import inputs
from test_testudo_settlement import Broker
from test_rc1_delayed_fees import fee
from test_rc1_opening_cash import LINKS, postings


def frame(close, *, prior=None, gap=None, balanced=False):
    args = inputs(initial=prior is None, band=True)
    state, market, account = args["snapshot"], args["market"], args["account"]
    calendar = closing_calendar(close)
    opening = calendar.next_session(close).date()
    dates = calendar.sessions_window(close, -4).date
    book = state.portfolio.book
    days = tuple(day.model_copy(update={"session": dt}) for day, dt in zip(book.history, dates, strict=True))
    age = len(calendar.sessions_in_range(book.session, close)) - 1
    lots = tuple(lot.model_copy(update={"age": lot.age + age}) for lot in book.holdings)
    book = book.model_copy(update=dict(history=days, session=close, holdings=lots, cash=D(3000 if balanced else 0)))
    portfolio = state.portfolio.model_copy(update=dict(book=book, band=None if balanced else state.portfolio.band))
    nav = state.peak + book.cash
    signals = state.signals.model_copy(update=dict(session=close, navs=(float(nav),) * 40))
    checkpoint = replace(state.decision.checkpoint, session=close, closes=portfolio.elapsed + 1)
    decision = replace(state.decision, checkpoint=checkpoint, next_open=opening)
    state = state.model_copy(update=dict(decision=decision, signals=signals, portfolio=portfolio, peak=nav))
    account = account.model_copy(update=dict(session=opening, price_session=close, recover_from=gap))
    if prior:
        account = account.model_copy(update=dict(balances=prior.balances.copy(), cash=prior.cash))
    marks = {sid: row.model_copy(update={"session": close}) for sid, row in args["marks"].items()}
    return args | dict(snapshot=state, market=market.model_copy(update={"session": close}), account=account,
                       marks=marks, shadow_nav=nav, buying_power=account.cash)


def reserve(db, args, pages, previous=None):
    proposal = drill.preview(db, previous=previous, pages=pages, **args)
    with pytest.raises(ValueError):
        drill.admit(db, expected_digest="0"*64, previous=previous, pages=pages, **args)
    drill.admit(db, expected_digest=proposal.digest, previous=previous, pages=pages, **args)
    return proposal.digest


def run(dsn, digest, broker, price=D(1)):
    response = None
    while True:
        with psycopg.connect(dsn, autocommit=True) as db:
            seen = broker.observe()
            params = dict(power=broker.cash, multiplier=D(1), fill=response)
            state, issue = drill.advance(db, digest, seen, **params)
        with psycopg.connect(dsn, autocommit=True) as db:
            assert drill.advance(db, digest, seen, **params) == (state, None)
        if not issue:
            assert state.complete
            return state
        assert state.pending == issue
        response = broker.fill(issue, price if issue.side == "sell" else D(1))


def seed(dsn):
    args = frame(inputs()["market"].session, balanced=True)
    broker = Broker(args["account"])
    with psycopg.connect(dsn, autocommit=True) as db:
        drill.initialize(db)
        digest = reserve(db, args, {broker.account.session: []})
    run(dsn, digest, broker)
    return digest, broker


def pages(broker, day):
    start = broker.account.session
    return {start: broker.rows} | {start + timedelta(days=i): [] for i in range(1, (day - start).days + 1)}


@pytest.mark.parametrize("price", [D(1), D(".000001")])
def test_band_through_next_verified_opening(disposable_database, price):
    origin, prior = seed(disposable_database)
    args = frame(prior.account.session, prior=prior)
    broker = Broker(args["account"])
    broker.commands.update(prior.commands)
    history = pages(prior, broker.account.session)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        digest = reserve(db, args, history, origin)
        state, issue = drill.advance(db, digest, broker.observe(), power=broker.cash, multiplier=D(1))
        assert issue.side == "sell"
    with psycopg.connect(disposable_database, autocommit=True) as db:
        assert drill.advance(db, digest, broker.observe(), power=broker.cash, multiplier=D(1)) == (state, None)
        response = broker.fill(issue, price)
        with pytest.raises((ValueError, PaperReadBlocked)):
            drill.advance(db, digest, broker.observe(), power=broker.cash, multiplier=D(1))
        next_args = frame(broker.account.session, prior=broker, balanced=True)
        with pytest.raises(ValueError):
            drill.preview(db, previous=digest, pages=pages(broker, next_args["account"].session), **next_args)
        state, issue = drill.advance(db, digest, broker.observe(), power=broker.cash, multiplier=D(1), fill=response)
    while issue:
        response = broker.fill(issue)
        with psycopg.connect(disposable_database, autocommit=True) as db:
            state, issue = drill.advance(db, digest, broker.observe(), power=broker.cash, multiplier=D(1), fill=response)
    assert state.complete and len(state.fills) == (3 if price == 1 else 1)
    next_args = frame(broker.account.session, prior=broker, balanced=True)
    evidence = pages(broker, next_args["account"].session)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with pytest.raises((ValueError, PaperReadBlocked)):
            drill.preview(db, previous=digest, pages=evidence | {broker.account.session: []}, **next_args)
        next_id = reserve(db, next_args, evidence, digest)
    assert run(disposable_database, next_id, Broker(next_args["account"])).complete


def test_gap_rechecks_every_day_and_uses_latest_only(disposable_database):
    digest, broker = seed(disposable_database)
    day = broker.account.session
    close = closing_calendar(day).next_session(day).date()
    args = frame(close, prior=broker, gap=day, balanced=True)
    evidence = pages(broker, args["account"].session)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with pytest.raises(PaperReadBlocked):
            drill.preview(db, previous=digest, pages={day: broker.rows}, **args)
        with pytest.raises(ValueError):
            drill.preview(db, previous=digest, pages=evidence | {close: broker.rows}, **args)
        with pytest.raises(ValueError):
            drill.preview(db, previous=digest, pages=evidence, **frame(close, prior=broker, balanced=True))
        next_id = drill.preview(db, previous=digest, pages=evidence, **args).digest
        admission = dict(expected_digest=next_id, previous=digest, pages=evidence, **args)
        with pytest.raises(ValueError):
            drill.admit(db, **admission)
        with pytest.raises(ValueError):
            drill.admit_reviewed_gap(db, reviewed_anchor=close, **admission)
        drill.admit_reviewed_gap(db, reviewed_anchor=day, **admission)
        with pytest.raises(ValueError):
            drill.advance(db, digest, broker.observe(), power=broker.cash, multiplier=D(1))
    assert run(disposable_database, next_id, Broker(args["account"])).complete


def test_foreign_schema_and_ambient_transaction_are_refused(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with db.transaction(), pytest.raises(ValueError):
            drill.initialize(db)
        db.execute("CREATE SCHEMA stocker_rebuild")
        with pytest.raises(ValueError):
            drill.initialize(db)


@pytest.mark.parametrize("repeat", [True, False])
def test_mixed_weekend_cash_precedes_sizing_and_rechecks_original_pages(disposable_database, repeat):
    digest, broker = seed(disposable_database)
    friday = broker.account.session
    args = frame(friday, prior=broker, balanced=True)
    monday = args["account"].session
    saturday = friday + timedelta(days=1)
    history = pages(broker, monday)
    history[saturday] = [fee("CAT", trade=friday, posted=saturday)]
    if repeat:
        history[saturday][0]["id"] = history[friday][0]["id"]
    history[monday] = postings(monday)
    links = tuple(cash.Link.model_validate(dict(row, claim=dict(row["claim"], payable=str(friday))))
                  for row in LINKS)
    args["buying_power"] = broker.cash + D(".99")
    account = args["account"].model_copy(update={"cash": args["buying_power"]})
    review = cash.dated(account, broker.cash, {d: rows for d, rows in history.items() if d > friday},
                        links=links)
    args["account"] = account.model_copy(update={"cash_review": review})
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with pytest.raises(PaperReadBlocked):
            drill.preview(db, previous=digest, pages=history | {saturday: []}, **args)
        if repeat:
            with pytest.raises(ValueError):
                reserve(db, args, history, digest)
            assert db.execute("SELECT count(*) FROM testudo_drill.openings").fetchone() == (1,)
            return
        next_id = reserve(db, args, history, digest)
        assert db.execute("SELECT digest FROM testudo_drill.seen WHERE kind='activity' AND identifier=%s",
                          (history[saturday][0]["id"],)).fetchone() == (next_id,)
    second = Broker(args["account"])
    second.rows = history[monday]
    assert run(disposable_database, next_id, second).complete
    following = frame(monday, prior=second, balanced=True)
    evidence = pages(second, following["account"].session)
    with psycopg.connect(disposable_database, autocommit=True) as db:
        with pytest.raises(ValueError):
            drill.preview(db, previous=next_id, pages=evidence, **following)
        reserve(db, following, evidence | {saturday: history[saturday]}, next_id)
