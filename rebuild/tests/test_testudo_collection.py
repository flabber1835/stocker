"""Archive identities survive one independently classified native observation."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest

from stocker_batch import figi_cache, rc1_actions, rc1_collect, rc1_daily, rc1_panel, rc1_prices, rc1_universe
from stocker_batch import testudo, testudo_collection as source, testudo_daily
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_figi_cache import UNKNOWN, YES
from test_testudo import epoch_panel
from test_testudo_daily import snapshot


@pytest.fixture
def history(monkeypatch):
    data = epoch_panel(monkeypatch)
    frames = testudo.sessions(data)
    next(frames)
    return history_for(data, snapshot(next(frames)), snapshot(next(frames)))


def history_for(data, prior, expected):
    prev, day = prior.signals.session, expected.signals.session
    end = data.days.index(day) + 1
    entries, links, rows, quotes = {}, {}, {}, {}
    for sid, stock in data.stocks.items():
        key = UUID(int=500 - stock.asset.asset_id.int)
        asset = stock.asset.model_copy(update={"asset_id": key})
        entries[key] = figi_cache.Entry(asset, prev, YES, data.days[0])
        links[key] = source.Link(asset=asset, security_id=sid, issuer_id="SID:" + sid,
                                signal_scale=D(2), cusip=f"{key.int:09d}")
        bars = tuple(b.model_copy(update={"signal_close": b.signal_close / 2}) for b in stock.bars[end-301:end])
        rows[key] = rc1_universe.Series(asset, data.days[0], prev, bars[:-1])
        raw, signal = stock.opens[day]
        quotes[asset.ticker] = rc1_prices.Quotes(bars=(bars[-1],), raw_open=str(raw), signal_open=str(signal / 2))
    old = rc1_panel.History(figi_cache.Catalog(prev, entries), rows, {d: data.spy[d] for d in data.days[end-301:end-1]})
    today = rc1_prices.Prices((day,), quotes, {d: data.spy[d] for d in (prev, day)})
    return prior, expected, old, rc1_panel.assemble(figi_cache.Catalog(day, entries), today, {}, previous=old), links


def test_native_roll_matches_uninterrupted_with_different_ids_and_units(history, disposable_database, monkeypatch):
    prior, expected, previous, panel, links = history
    day = panel.catalog.session
    data = panel.prices, rc1_actions.Capture(day, day, {})
    receipt = bytes(range(32))
    monkeypatch.setattr(rc1_daily, "verified_receipt", lambda *_a, **_k: (data, receipt))
    monkeypatch.setattr(rc1_collect, "inventory", lambda *_: (panel.catalog, panel.catalog.entries))
    with psycopg.connect(disposable_database, autocommit=True) as db:
        def run(pin, history=previous, **kwargs):
            return source.retained(db, None, prior, history, links, pinned=source.link_digest(links),
                                   receipt=pin, **kwargs)
        with pytest.raises(PlanningRefused):
            run(bytes(32), prior_receipt=receipt)
        with pytest.raises(PlanningRefused):
            run(receipt, prior_receipt=bytes(32))
        with pytest.raises(PlanningRefused):
            run(receipt)
        result = run(receipt, prior_receipt=receipt)
        rolled, tape = result.panel, result.tape
        assert result.actions is result.earlier is data[1]
        boundary_day = prior.portfolio.book.session
        initial = rc1_actions.Capture(*action_window(boundary_day, boundary_day), {})
        digest = source.boundary_digest(boundary_day, initial)
        with pytest.raises(PlanningRefused):
            run(receipt, boundary=initial, boundary_sha256=digest)
        with pytest.raises(PlanningRefused):
            run(receipt, replace(previous, catalog=None), boundary=initial, boundary_sha256="wrong")
        fresh = {k: replace(v, since=day, observed=day) for k, v in panel.catalog.entries.items()}
        monkeypatch.setattr(rc1_collect, "inventory", lambda *_: (figi_cache.Catalog(day, fresh), fresh))
        first = run(receipt, replace(previous, catalog=None), boundary=initial, boundary_sha256=digest)
        assert first.tape == tape and first.earlier is initial
    assert rolled == panel
    assert testudo_daily.advance(prior, tape) == expected
    assert tape.market.quotes[prior.portfolio.book.holdings[0].security_id].raw_open == D(401)


def test_wrong_issuer_basis_identity_scope_or_prior_prices_fail(history):
    prior, _, _, panel, links = history
    sid = prior.portfolio.book.holdings[0].security_id
    key = next(k for k in links if links[k].security_id == sid)
    pin = source.link_digest(links)

    def run(current, values, digest=None):
        return source.capture(current, panel, values, pinned=digest or source.link_digest(values), events=())

    with pytest.raises(PlanningRefused):
        run(prior, links, "stale")
    for change in (dict(issuer_id="wrong"), dict(signal_scale=D(1)), dict(previous_signal=D(999)),
                   dict(asset=links[key].asset.model_copy(update={"ticker": "OTHER"}))):
        with pytest.raises(PlanningRefused):
            run(prior, links | {key: links[key].model_copy(update=change)})
    missing = links.copy()
    missing.pop(key)
    with pytest.raises(PlanningRefused):
        run(prior, missing)
    with pytest.raises(PlanningRefused):
        run(prior.model_copy(update={"decision": replace(prior.decision, next_open=prior.signals.session)}), links)
    assert pin == source.link_digest(links)
    current = panel.catalog.entries[key]
    panel.catalog.entries[key] = replace(current, asset=current.asset.model_copy(update={"ticker": "OTHER"}))
    with pytest.raises(PlanningRefused, match="Verify the dated listing"):
        run(prior, links)


def test_validated_daily_and_previous_observations_need_no_provider_files(history):
    prior, expected, previous, panel, links = history
    day, earlier = panel.catalog.session, prior.signals.session
    action = rc1_actions.Capture(*action_window(day, day), {})
    old = rc1_actions.Capture(*action_window(earlier, earlier), {})
    today = SimpleNamespace(receipt=SimpleNamespace(session=day), receipt_sha256="ab"*32,
                            actions=action, catalog=panel.catalog, prices=panel.prices)
    before = SimpleNamespace(receipt=SimpleNamespace(session=earlier), receipt_sha256="cd"*32, actions=old)
    params = dict(pinned=source.link_digest(links), receipt=bytes.fromhex(today.receipt_sha256),
                  prior_receipt=bytes.fromhex(before.receipt_sha256), observation=today, prior_observation=before)

    def run(**changes):
        return source.retained(None, None, prior, previous, links, **(params | changes))

    result = run()
    assert result.earlier is old and result.actions is action
    assert testudo_daily.advance(prior, result.tape) == expected
    for change in (dict(receipt=bytes(32)), dict(prior_receipt=bytes(32)), dict(prior_receipt=None),
                   dict(prior_observation=None), dict(observation=None)):
        with pytest.raises(PlanningRefused):
            run(**change)
    before.receipt.session = day
    with pytest.raises(PlanningRefused):
        run()


def test_verified_ordinary_dividend_only(history):
    prior, _, _, panel, links = history
    lot = prior.portfolio.book.holdings[0]
    link = next(x for x in links.values() if x.security_id == lot.security_id)
    day = str(panel.catalog.session)
    row = dict(id=str(UUID(int=1)), symbol=link.asset.ticker, cusip=link.cusip, ex_date=day,
               payable_date=day, rate=D(".5"), special=False, currency="USD", **{"foreign": False})
    payment, = source._events(prior, links, panel.catalog, {"cash_dividends": [row]})
    assert payment.security_id == lot.security_id and payment.per_share == D(".5")
    for change in (dict(cusip="999999999"), dict(special=True), dict(symbol="OTHER")):
        with pytest.raises(PlanningRefused):
            source._events(prior, links, panel.catalog, {"cash_dividends": [row | change]})
    with pytest.raises(PlanningRefused):
        source._events(prior, links, panel.catalog, {"stock_dividends": [row]})
    key = link.asset.asset_id
    panel.catalog.entries[key] = replace(panel.catalog.entries[key], decision=UNKNOWN)
    with pytest.raises(PlanningRefused, match="classification"):
        source._events(prior, links, panel.catalog, {"cash_dividends": [row]})


def test_late_corresponding_held_payment_requires_original_terms(history):
    prior, _, _, current, links = history
    book = prior.portfolio.book
    link = next(x for x in links.values() if x.security_id == book.holdings[0].security_id)
    row = dict(symbol=link.asset.ticker, process_date=str(book.session), ex_date=str(book.session), rate=D(1))

    def capture(*items):
        return rc1_actions.Capture(book.session, current.catalog.session, {"cash_dividends": list(items)})

    before = capture(row)
    source._check_earlier(book, links, capture(row), before)
    source._check_earlier(book, links, capture(), capture(dict(row, process_date="2010-01-01")))
    with pytest.raises(PlanningRefused):
        source._check_earlier(book, links, capture(), None)
    for new, old in [(capture(row), capture()), (capture(dict(row, rate=D(2))), before), (capture(), before)]:
        with pytest.raises(PlanningRefused, match="earlier terms"):
            source._check_earlier(book, links, new, old)


def test_announcement_cannot_disappear_before_due_or_during_rolloff(history):
    monday, tuesday, wednesday = (date(2026, 12, day) for day in (21, 22, 23))
    link = next(iter(history[-1].values()))
    assert "outstanding" not in link.model_dump()
    names, codes = {link.asset.ticker}, {link.cusip}
    terms = dict(id=str(UUID(int=77)), symbol=link.asset.ticker, cusip=link.cusip, rate=D(".5"),
                 ex_date=str(wednesday), process_date=str(wednesday))

    def capture(day, *records):
        return rc1_actions.Capture(*action_window(day, day), {"cash_dividends": list(records)})

    previous, empty = capture(monday, terms), capture(tuesday)
    for current in [empty, capture(tuesday, dict(terms, rate=D(".1")))]:
        with pytest.raises(PlanningRefused, match="announced terms"):
            source.check_announced(monday, tuesday, names, codes, current, previous, carry=())
    # The stateless account rehearsal must stop at the first omission too.
    with pytest.raises(PlanningRefused, match="announced terms"):
        source.check_announced(monday, tuesday, names, codes, empty, previous)
    kept = source.check_announced(monday, tuesday, names, codes, capture(tuesday, terms), previous, carry=())
    assert len(kept) == 1
    assert not source.check_announced(tuesday, wednesday, names, codes, capture(wednesday, terms),
                                      capture(tuesday, terms), carry=kept)
    # An early processing date rolling out of range cannot erase an obligation.
    expired = capture(monday, dict(terms, process_date="2026-12-14"))
    carry = source.check_announced(monday, tuesday, names, codes, empty, expired, carry=())
    saved = link.model_copy(update={"outstanding": carry})
    loaded = source.Link.model_validate_json(saved.model_dump_json())
    assert len(loaded.outstanding) == 1
    with pytest.raises(PlanningRefused, match="announced terms"):
        source.check_announced(tuesday, wednesday, names, codes, capture(wednesday), empty,
                               carry=loaded.outstanding)
