"""Reviewed cash exit. Synthetic identity, synthetic action window and real book arithmetic."""

from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
import json
from types import SimpleNamespace as NS

import pytest

from stocker_batch import aegis_books as books, aegis_cash as cash, aegis_journal as ledger
from stocker_batch import aegis_market, aegis_max, aegis_panel as panel, ranking, rc1_prices, testudo
from stocker_batch.planning import closing_calendar
from test_aegis_books import CODE, DAY, KEY, PRIOR, asset, capture, frame, terms
from test_aegis_daily import DAY as LAUNCH, first, launch, restart

START = date(2026, 10, 1)
REVIEW = cash.Review(str(DAY), str(PRIOR), "e" * 64, "d" * 64, str(KEY), "T0", "NYSE",
                     "I0", "composite", "class", CODE, "47.25", "synthetic")


@pytest.fixture
def held(monkeypatch):
    monkeypatch.setattr(cash, "REVIEWED", (REVIEW,))
    seed, obs = frame()
    seed["books"][str(START)] = seed["books"].pop(books.MAIN)
    seed["books"][books.MAIN] = frame(False)[0]["books"][books.MAIN]
    obs.receipt_sha256, obs.digest = REVIEW.receipt, REVIEW.observation
    obs.eligible[KEY].asset.exchange = REVIEW.exchange
    obs.prices.equities["T0"] = rc1_prices.Quotes(bars=(None,), raw_open=None, signal_open=None)
    return seed, obs


def test_cash_before_open_no_trade_no_quote_and_normal_cooldown(held):
    seed, obs = held
    del seed["assets"][str(KEY)]["cusip"]
    cross = panel.roll(seed, obs, capture())
    assert not cross.quotes and not cross.assets and cross.identities[str(KEY)]["sid"] == "S0"
    assert obs.prices.equities["T0"].bars == (None,) and str(KEY) in seed["assets"]
    book = seed["books"][str(START)].book
    settled = books.delayed_settlement(book, NS(session=DAY, events=cross.events["S0"], quotes={}), {})
    assert settled.released == ((0, "S0"),) and not settled.holdings and not settled.claims
    assert settled.open_credit == 0 and settled.close_credit == Decimal("118.125")
    other = {str(i): asset(i) for i in range(1, 26)}
    order = ranking.durable_leadership(books.ranked(other, PRIOR))
    history = tuple(ranking.RankDay(session=str(d.date()), order=order)
                    for d in closing_calendar(DAY).sessions_window(PRIOR, -4))
    for k, p in seed["books"].items():
        seed["books"][k] = testudo.Portfolio(profile="testudo/1", groups=(), band=None,
                                              book=p.book.model_copy(update={"history": history}))
    seed.update(prices={x["sid"]: x["raw"] for x in other.values()}, spy=[1.] * 253, delayed={},
                levels=[1.] * 41, stops=[0] * 19)
    controller = NS(expected=lambda day: (aegis_max.Helper(START, 60),))
    state = aegis_market.State(session=DAY, spy_close=100., bil_close=90., levels=(1.,) * 20)
    context = NS(state=state, gap=1., safe=1., spy=0., vol=0., spy_index=1., rates=False)
    updated, close = books.advance(seed, controller, replace(cross, assets=other), context)
    assert close.nav == close.op == 10
    assert close.helpers[START].op == close.helpers[START].nav == 128.125
    after = updated["books"][str(START)].book
    assert after.cash == Decimal("128.125") and not after.holdings and not after.claims
    item, = after.cooling
    assert (item.slot, item.age, item.security_id) == (0, 0, "S0")
    assert seed["books"][str(START)].book.cash == 10


@pytest.mark.parametrize("fault", ["pin", "payload", "identity", "issuer", "exchange", "cusip", "class",
                                   "main", "leader", "not_held", "entered", "claim", "action", "previous",
                                   "price", "opening", "duplicate", "without_review", "other_day"])
def test_incomplete_or_contradictory_evidence_cannot_retire(held, monkeypatch, fault):
    seed, obs = held
    prior = capture()
    if fault == "pin":
        obs.receipt_sha256 = "a" * 64
    elif fault == "payload":
        obs.digest = "a" * 64
    elif fault == "identity":
        obs.eligible.clear()
    elif fault == "issuer":
        seed["assets"][str(KEY)]["issuer"] = "I1"
    elif fault == "exchange":
        obs.eligible[KEY].asset.exchange = "NASDAQ"
    elif fault == "cusip":
        seed["assets"][str(KEY)]["cusip"] = "other"
    elif fault == "class":
        obs.eligible[KEY].decision.share_class = "other"
    elif fault == "main":
        seed["books"][books.MAIN] = seed["books"][str(START)]
    elif fault == "leader":
        seed["prices"]["S0"] = 10.
    elif fault == "not_held":
        seed["books"].pop(str(START))
    elif fault in ("entered", "claim"):
        name = "entries" if fault == "entered" else "claims"
        p = seed["books"][books.MAIN]
        p.book = p.book.model_copy(update={name: (NS(security_id="S0"),)})
    elif fault in ("action", "previous"):
        del seed["assets"][str(KEY)]["cusip"]
        conflict = capture(forward_splits=[terms(symbol="OTHER", old_rate=1, new_rate=2)])
        if fault == "action":
            obs.actions = conflict
        else:
            prior = conflict
    elif fault == "price":
        obs.prices = frame()[1].prices
    elif fault == "opening":
        obs.prices.equities["T0"] = rc1_prices.Quotes(bars=(None,), raw_open="20", signal_open="20")
    elif fault == "duplicate":
        monkeypatch.setattr(cash, "REVIEWED", (REVIEW, REVIEW))
    elif fault == "without_review":
        monkeypatch.setattr(cash, "REVIEWED", ())
    else:
        monkeypatch.setattr(cash, "REVIEWED", (replace(REVIEW, session=str(PRIOR)),))
    with pytest.raises(ValueError):
        panel.roll(seed, obs, prior)


def test_pins_link_both_inputs_and_bind_reviewed_fields(held):
    _, obs = held
    assert cash.evidence(DAY, obs.receipt_sha256, obs.digest) == {"cash_reviews": [asdict(REVIEW)]}
    assert cash.evidence(DAY, "other", "other") == {}
    for args in ((PRIOR, REVIEW.receipt, REVIEW.observation), (DAY, "x", REVIEW.observation),
                 (DAY, REVIEW.receipt, "x")):
        with pytest.raises(ValueError):
            cash.evidence(*args)


def test_unexpected_review_rejected_even_with_consistent_cache_link(tmp_path, launch):
    first(tmp_path, launch)
    path = tmp_path / "history" / f"{LAUNCH}.json"
    row = json.loads(path.read_bytes())
    assert "cash_reviews" not in row
    row["cash_reviews"] = [asdict(REVIEW)]
    raw = ledger.encode(row)
    path.write_bytes(raw)
    cache = tmp_path / "latest.gz"
    cache.write_bytes(ledger.digest(raw).encode() + cache.read_bytes()[64:])
    with pytest.raises(ValueError):
        restart(tmp_path, launch[0])
