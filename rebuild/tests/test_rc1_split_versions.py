"""A split observation belongs to one provider event across overlapping captures."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest

from stocker_batch import figi_cache, postgres, rc1_actions, rc1_collect, rc1_formation, rc1_handover, rc1_history
from stocker_batch import rc1_panel, rc1_prices
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_figi_cache import YES
from test_rc1_candidate_split import KEY, SID, SYMBOL, split_case
from test_rc1_formation import CASH, panel
from test_rc1_handover import DAY, OPEN, SIM, database
from test_rc1_rehearsal_actions import rehearsal


IDENTIFIER = str(UUID(int=991))


def reload_panel(monkeypatch, panel):
    day = panel.catalog.session
    state = rc1_collect.Rolling(series=panel.series, spy=panel.spy, opens={}, bill="100")
    digest, payload = rc1_collect.encode(day, False, "daily", state)
    monkeypatch.setattr(rc1_collect.figi_cache, "read", lambda *_: panel.catalog)
    catalog, saved = rc1_collect.restore(None, (day, False, "daily", digest, payload))
    assert rc1_collect.encode(day, False, "daily", saved) == (digest, payload)
    return rc1_panel.History(catalog, saved.series, saved.spy)


def advance(prior, actions, price=200, signal=None):
    day = prior.catalog.session + timedelta(days=1)
    rc1_actions._validate(actions, *action_window(day, day), set())
    signal = signal or price
    bar = prior.series[KEY].bars[-1].model_copy(update=dict(session=day, raw_close=Decimal(price),
                                                          signal_close=float(signal)))
    quote = rc1_prices.Quotes(bars=(bar,), raw_open=str(price), signal_open=str(signal))
    prices = rc1_prices.Prices((day,), {SYMBOL: quote}, {prior.catalog.session: 100., day: 101.})
    return rc1_panel.assemble(replace(prior.catalog, session=day, entries={KEY: prior.catalog.entries[KEY]}),
                              prices, actions, previous=prior)


@pytest.mark.parametrize("field", ["source_cusip", "acquirer_cusip"])
def test_retained_fingerprint_cannot_authorize_an_extra_split_party(monkeypatch, field):
    prior, current, today, actions = split_case(1, 3)
    row = actions["forward_splits"][0]
    row.update(cusip="123456789")
    row[field] = "111111111"
    # Simulate the earlier reader which saw no ticker conflict on this row.
    with monkeypatch.context() as old:
        old.setattr(rc1_history, "split_identity_conflict", lambda r: False)
        panel = rc1_panel.assemble(current, today, actions, previous=prior)
    saved = reload_panel(monkeypatch, panel)
    assert all(saved.series[KEY].bars) and saved.series[KEY].applied_splits
    with pytest.raises(PlanningRefused) as refused:
        advance(saved, actions, price=134)
    assert refused.value.reason == "RC1_ACTION_VERSION_CONFLICT"


@pytest.mark.parametrize("role", ["ordinary", "leader", "already_adjusted"])
def test_changed_provider_split_cannot_repeat_after_serialization(monkeypatch, role):
    prior, current, today, actions = split_case(adjusted=role == "already_adjusted")
    row = actions["forward_splits"][0]
    row.update(cusip="123456789")
    rc1_actions._validate(actions, *action_window(current.session, current.session), set())
    leaders = {SID: prior.series[KEY].bars[-1].signal_close} if role == "leader" else {}
    daily = rc1_panel.assemble(current, today, actions, previous=prior, leaders=leaders)
    saved = reload_panel(monkeypatch, daily)
    tomorrow = str(current.session + timedelta(days=1))
    for change in (dict(ex_date=tomorrow), dict(symbol="OTHER"), dict(new_symbol="OTHER"),
                   dict(new_rate=4, old_rate=2), dict(cusip="123456780"), dict(id=str(UUID(int=992)))):
        with pytest.raises(PlanningRefused) as refused:
            advance(saved, {"forward_splits": [row | change]})
        assert refused.value.reason == "RC1_ACTION_VERSION_CONFLICT"
    with pytest.raises(PlanningRefused):
        advance(saved, {"cash_dividends": [row]})
    # A separate capture can contain just the newly reported dividend.
    payment = dict(symbol=SYMBOL, ex_date=row["ex_date"], process_date=tomorrow, id=str(UUID(int=997)))
    with pytest.raises(PlanningRefused):
        advance(saved, {"cash_dividends": [payment]})
    repeated = advance(saved, actions, signal=400 if role == "already_adjusted" else 200)
    assert repeated.series[KEY].signal_scale == saved.series[KEY].signal_scale
    assert repeated.series[KEY].bars[-1].signal_close == 400
    if role == "already_adjusted":
        return
    quiet = reload_panel(monkeypatch, advance(saved, {}))
    next_date = str(quiet.catalog.session + timedelta(days=1))
    shifted = dict(row, ex_date=next_date)
    with pytest.raises(PlanningRefused):
        advance(quiet, {"forward_splits": [shifted]}, price=100)
    distinct = dict(shifted, id=str(UUID(int=993)))
    second = advance(quiet, {"forward_splits": [distinct]}, price=100)
    assert second.series[KEY].signal_scale == 4 and second.series[KEY].bars[-1].signal_close == 400


def test_original_ticker_is_retained_and_legacy_local_scale_cannot_stack(monkeypatch):
    prior, current, today, actions = split_case()
    saved = reload_panel(monkeypatch, rc1_panel.assemble(current, today, actions, previous=prior))
    series = saved.series[KEY]
    renamed = replace(series, asset=series.asset.model_copy(update={"ticker": "LATER"}))
    row = actions["forward_splits"][0]
    with pytest.raises(PlanningRefused):
        rc1_history.verify_split_versions({KEY: renamed}, {"forward_splits": [dict(row, id=str(UUID(int=992)))]})
    legacy = replace(saved, series={KEY: replace(series, applied_splits=())})
    assert advance(legacy, {}).series[KEY].signal_scale == 2
    with pytest.raises(PlanningRefused):
        advance(legacy, {"forward_splits": [dict(row, ex_date=str(current.session + timedelta(days=1)))]}, price=100)


def test_shifted_candidate_split_cannot_replace_the_published_panel(rehearsal):
    r = rehearsal
    assert SID not in r.plan["measurement_state"]["prices"] and SID not in r.plan["action_tickers"]
    r.next()
    row = dict(id=IDENTIFIER, symbol=SYMBOL, ex_date=str(r.day), process_date=str(r.day),
               old_rate=1, new_rate=2, cusip="123456789")
    r.actions = {"forward_splits": [row]}
    quote = r.prices.equities[SYMBOL]
    bar = quote.bars[-1].model_copy(update=dict(raw_close=Decimal(200), signal_close=200.))
    r.prices.equities[SYMBOL] = quote.model_copy(update=dict(raw_open=Decimal(200), signal_open=Decimal(200),
                                                            bars=(bar,)))
    r.close()
    before = rc1_collect.latest(r.db)
    _, saved = rc1_collect.restore(r.db, before)
    assert saved.series[KEY].signal_scale == 2
    r.next()
    r.actions = {"forward_splits": [dict(row, ex_date=str(r.day))]}
    assert r.run() == dict(status="blocked", reason="RC1_ACTION_VERSION_CONFLICT")
    assert rc1_collect.latest(r.db) == before
    assert not r.db.execute("SELECT FROM stocker_rebuild.rc1_publication WHERE session=%s", (r.day,)).fetchone()


@pytest.mark.parametrize("legacy", [False, True])
def test_handover_carries_screened_identity_and_preserves_old_digest(database, monkeypatch, legacy):
    source = replace(panel(), bill=Decimal("95"))
    stock = source.stocks[SID]
    row = dict(symbol=stock.asset.ticker, id=IDENTIFIER, ex_date=str(DAY), process_date=str(DAY),
               old_rate=1, new_rate=2)
    source.boundaries.update(rc1_history.action_index({"forward_splits": [row]}))
    bars = tuple(b.model_copy(update=dict(signal_close=b.signal_close / 2)) for b in stock.bars)
    last = bars[-1].model_copy(update=dict(raw_close=bars[-1].raw_close / 2))
    source.stocks[SID] = replace(stock, bars=(*bars[:-1], last))
    result = rc1_formation.replay(source, CASH) | dict(action_scope=rc1_actions.DELIVERY_SCOPE)
    digest = sha256(postgres.canonical_json(result)).hexdigest()
    args = database, None, DAY, CASH, SIM, digest
    cold = rc1_handover.rc1_cold_start
    monkeypatch.setattr(cold, "_calculate", lambda *a, **kw: (dict(sha256=digest), result, source))
    with monkeypatch.context() as prior_release:
        if legacy:
            # The earlier historical screen retained the ratio but discarded the provider identity.
            event, = source.boundaries[stock.asset.ticker]
            prior_release.setitem(source.boundaries, stock.asset.ticker, (replace(event, provider_id=None),))
        first = rc1_handover.publish(*args)
    original = rc1_collect.latest(database)
    assert rc1_handover.publish(*args) == first and rc1_collect.latest(database) == original
    catalog, saved = rc1_collect.restore(database, original)
    assert bool(saved.series[KEY].applied_splits) == (not legacy)
    previous = rc1_panel.History(catalog, saved.series, saved.spy)
    today = figi_cache.Catalog(OPEN, {KEY: figi_cache.Entry(stock.asset, OPEN, YES, OPEN)})
    quote = rc1_prices.Quotes(bars=(last.model_copy(update={"session": OPEN}),), raw_open="260", signal_open="260")
    prices = rc1_prices.Prices((OPEN,), {stock.asset.ticker: quote}, {DAY: 100., OPEN: 101.})
    shifted = {"forward_splits": [dict(row, ex_date=str(OPEN))]}
    with pytest.raises(PlanningRefused) as refused:
        rc1_panel.assemble(today, prices, shifted, previous=previous)
    assert refused.value.reason == "RC1_ACTION_VERSION_CONFLICT"
    if legacy:
        assert b"applied_splits" not in saved.model_dump_json().encode()
        assert rc1_panel.assemble(today, prices, {}, previous=previous).series[KEY].bars[-1]
