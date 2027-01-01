"""Offline payment and monthly rollover after an unowned cash-rate amendment."""

from copy import deepcopy
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import UUID

import pytest

from aegis_capture import replay, rate_rule
from stocker_batch import aegis_amendments, aegis_books as books, aegis_journal as log
from stocker_batch import aegis_market, aegis_max as am, figi, figi_cache, ranking, ranking_window
from stocker_batch import rc1_prices, sentinel_replay, testudo, testudo_evidence, wealth_v3
from stocker_batch.planning import closing_calendar, PlanningRefused
from test_aegis_amendments import CASH, NATIVE, _cash, _capture
from test_aegis_books import asset


EX = date(2026, 12, 21)
PRIOR, DEC, MON = date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 4)
ANCHOR = "a" * 64


def _assets():
    result = {}
    for i in range(25):
        row = asset(i)
        row["figi"] = [f"BBG{i:09d}", f"BBG{i + 50:09d}"]
        if i:
            del row["cusip"]
        else:
            row["ticker"] = "ESLT"
        result[str(UUID(int=1+i))] = row
    return result


def _seed():
    # Synthetic prior cash books with the XNYS monthly helper roster and 4-day rank history.
    calendar = closing_calendar(PRIOR)
    dates = tuple(calendar.sessions_in_range(am.START, PRIOR).date)
    launches = tuple(am.Helper(d, len(dates) - i) for i, d in enumerate(dates)
                     if i and d.month != dates[i-1].month)
    controller = am.Controller([1.] * 251)
    controller.native = sentinel_replay.Checkpoint(
        PRIOR, len(dates), (0.,) * 5, sentinel_replay.Stress(), False, False, 0, 0, False, False, 0)
    controller.navs = (am.SEED,) * 40
    controller.helpers = am.roster(launches, PRIOR, PRIOR)
    items = _assets()
    order = ranking.durable_leadership(books.ranked(items, PRIOR))
    history = tuple(ranking.RankDay(session=str(d), order=order)
                    for d in calendar.sessions_window(PRIOR, -4).date)
    book = wealth_v3.Book(session=PRIOR, initialized=False, formation_started=False,
                         cash=Decimal(50000), history=history)
    keys = [books.MAIN, *(str(h.start) for h in controller.helpers)]
    holdings = {key: testudo.Portfolio(profile="testudo/1", book=book, groups=(), band=None) for key in keys}
    levels = (1.01, 1.) * 10
    context = aegis_market.State(session=PRIOR, spy_close=100., bil_close=90., levels=levels)
    state = dict(session=str(PRIOR), books=holdings, assets=items, delayed={}, levels=[1.] * 41,
                 prices={r["sid"]: r["raw"] for r in items.values()}, stops=[0] * 19,
                 spy=[1.] * 233 + list(levels), context=context.model_dump(mode="json"))
    books.validate(state, controller)
    assert len(holdings) == 63
    return log.Verified(state, NS(next_open=DEC), ANCHOR), controller


def _terms(day, amount, **changes):
    row = _cash(77, str(EX), str(MON), rate=Decimal(amount or "1"), symbol="ESLT", currency=None)
    return _capture(day, [dict(row, **changes)] if amount is not None else [])


def _obs(day, amount="0.832", **changes):
    entries, quotes = {}, {}
    for i, (uid, item) in enumerate(_assets().items()):
        ticker = item["ticker"]
        identity = figi.Identity(asset_id=UUID(uid), ticker=ticker, exchange="NASDAQ")
        decision = figi.Decision(status="eligible", composite=item["figi"][0],
                                 share_class=item["figi"][1], kind="Common Stock", broad="Common Stock")
        entries[identity.asset_id] = figi_cache.Entry(identity, day, decision, PRIOR)
        price = 167 + i if day == DEC else 168 + i
        bar = ranking_window.Observation(session=str(day), raw_close=str(price), signal_close=float(price),
                                          volume=400000.)
        quotes[ticker] = rc1_prices.Quotes(bars=(bar,), raw_open=str(price), signal_open=str(price))
    actions = _terms(day, amount, **changes)
    rid = sha256(str(day).encode()).hexdigest()
    digest = sha256(json.dumps(actions.groups, default=str, sort_keys=True).encode()).hexdigest()
    return testudo_evidence.Record(NS(session=day, version="rc1-daily-1"), b"", rid, b"",
                                   figi_cache.Catalog(day, entries), rc1_prices.Prices((day,), quotes, {}),
                                   actions, None, None, digest)


def _absence(ex, sid, ticker):
    assert (ex, sid, ticker) == (EX, "S0", "ESLT")
    return True


def _decode(payload, day, observation):
    assert payload == str(day).encode() and observation.receipt.session == day
    market = aegis_market.Observation(session=day, prior_spy_close=100., prior_bil_close=90.,
        spy_close=100., spy_cash=0., bil_open=90., bil_close=90., bil_cash=0., bil_ratio=1.)
    cal = closing_calendar(day)
    return market, {cal.session_offset(day, delta).date(): 400 for delta in (-2, -128)}, NATIVE


def _through_monday(root):
    root.mkdir(mode=0o700)
    for name in ("history", "context"):
        (root / name).mkdir(mode=0o700)
    tip, controller = _seed()
    original = deepcopy(controller)
    prior = _terms(PRIOR, "1")
    december, monday = _obs(DEC), _obs(MON)
    expected = replay._expected(prior, december.actions)
    receipts, digests = {}, {}
    with replay._paired() as witnessed:
        for current in (december, monday):
            day = current.receipt.session
            tip = log.append(root, tip, controller, current, prior, str(day).encode(), _decode, unheld=_absence)
            entry = json.loads(log.read(root / "history" / f"{day}.json"))
            assert entry.get("action_reviews", []) == ([expected] if day == DEC else [])
            assert len(entry["ballot"]) == tip.reading.voters == 60
            assert len(tip.state["books"]) == (63 if day == DEC else 64)
            assert not tip.state["delayed"] and not tip.state.get("receivables")
            assert all(not p.book.claims for p in tip.state["books"].values())
            assert witnessed == [expected]
            receipts[day], digests[day] = current.receipt_sha256, current.digest
            prior = current.actions
        restored = log.restore(root, b"", ANCHOR, deepcopy(original), None, receipts, digests, repair=False)
    # Discarding the private comparison must also close the warm restart path.
    with pytest.raises(ValueError):
        log.restore(root, b"", ANCHOR, original, None, receipts, digests, repair=False)
    assert (tip.lineage, tip.reading) == (restored.lineage, restored.reading)
    assert log.serialize(tip.state) == log.serialize(restored.state)
    assert december.actions.groups[CASH][0]["rate"] == Decimal("0.832")
    assert len(tip.state["books"][str(MON)].book.entries) == 20
    assert len(tip.state["books"][books.MAIN].book.holdings) == 20
    return tip.lineage, tip.reading, log.serialize(tip.state)


def test_reconstruct_twice_and_restart_across_payment_and_monthly_formation(tmp_path):
    assert _through_monday(tmp_path / "one") == _through_monday(tmp_path / "two")


def test_original_strict_screen_cannot_cold_replay_the_earlier_date():
    tip, _ = _seed()
    with pytest.raises(PlanningRefused) as error:
        aegis_amendments.screen(tip.state, _obs(DEC), _terms(PRIOR, "1"), NATIVE, unheld=_absence)
    assert error.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"


def _after_correction():
    tip, _ = _seed()
    obs = _obs(DEC)
    with replay._paired():
        panel, baseline, audit = aegis_amendments.screen(
            tip.state, obs, _terms(PRIOR, "1"), NATIVE, unheld=_absence)
        assert panel == baseline and len(audit) == 1
    state = dict(tip.state, session=str(DEC), assets=panel.assets, announcements=panel.announcements,
                 identities=panel.identities, prices={x["sid"]: x["raw"] for x in panel.assets.values()})
    return state, obs.actions


@pytest.mark.parametrize("amount", ["1", "0.8320", "0.81", None])
def test_monday_new_disagreement_is_never_auto_cleared_even_if_historically_absent(amount):
    state, previous = _after_correction()
    obs = _obs(MON, amount)
    with pytest.raises(PlanningRefused) as error:
        aegis_amendments.screen(state, obs, previous, NATIVE, unheld=_absence)
    assert error.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    with pytest.raises(ValueError):
        rate_rule.rate_screen(state, obs, previous, NATIVE, unheld=_absence)


def test_monday_previous_is_the_actual_row_never_the_private_projection():
    state, actual = _after_correction()
    obs = _obs(MON)
    panel, baseline, audit = aegis_amendments.screen(state, obs, actual, NATIVE, unheld=_absence)
    assert baseline is None and audit == []
    assert not (panel.payments or panel.events or panel.receivables)
    with pytest.raises(PlanningRefused) as error:
        aegis_amendments.screen(state, obs, _terms(DEC, "1"), NATIVE, unheld=_absence)
    assert error.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"


@pytest.mark.parametrize("alias", ["composite", "share_class", "unrelated_warrant"])
def test_identifiers_from_excluded_listings_are_checked_before_absence_proof(alias):
    tip, _ = _seed()
    obs = _obs(DEC)
    listing = figi.Identity(asset_id=UUID(int=555), ticker="OTHER", exchange="NYSE")
    fields = dict(composite="BBG000009999", share_class="BBG000009998")
    warrant = alias == "unrelated_warrant"
    if warrant:
        fields["share_class"] = None
    else:
        fields[alias] = getattr(obs.eligible[UUID(int=1)].decision, alias)
    decision = figi.decide(listing, {"data": [dict(ticker="OTHER", exchCode="US", marketSector="Equity",
        compositeFIGI=fields["composite"], shareClassFIGI=fields["share_class"],
        securityType="Equity WRT" if warrant else "ETP", securityType2="Warrant" if warrant else "ETF")]})
    assert decision.status == "excluded"
    obs.catalog.entries[listing.asset_id] = figi_cache.Entry(listing, DEC, decision, DEC)
    assert listing.asset_id not in obs.eligible
    if warrant:
        _, _, audit = rate_rule.rate_screen(tip.state, obs, _terms(PRIOR, "1"), NATIVE, unheld=_absence)
        assert len(audit) == 1
        return
    proof = Mock(side_effect=AssertionError("must refuse before an absence proof"))
    with pytest.raises(rate_rule.Refused) as refused:
        rate_rule.rate_screen(tip.state, obs, _terms(PRIOR, "1"), NATIVE, unheld=proof)
    assert refused.value.step is rate_rule.Refusal.PRESENT_ALIAS
    proof.assert_not_called()
