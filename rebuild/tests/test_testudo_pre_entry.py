"""Preserve earlier economic dates across the rolling window and a later entry."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import psycopg
import pytest

from stocker_batch import rc1_actions, testudo_roll as roll
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_testudo_collection import history
from test_testudo_daily import frames
from test_testudo_roll import start


def observed(day, *items):
    return rc1_actions.Capture(*action_window(day, day), {"cash_dividends": list(items)})


def test_disappeared_before_entry_blocks_on_due_date(start, disposable_database):
    init, prior, expected, path, current, _, links = start
    day = expected.signals.session
    book = prior.portfolio.book
    name = (book.entries or book.holdings)[0].security_id
    key = next(k for k, link in links.items() if link.security_id == name)
    old = day - timedelta(days=15)
    term = dict(id=str(UUID(int=7)), process_date=str(old), ex_date=str(day),
                symbol=links[key].asset.ticker)
    hints = SimpleNamespace(panel=SimpleNamespace(catalog=SimpleNamespace(session=old)),
                            earlier=observed(old, term), actions=observed(old, term), outstanding={})
    # The name was unowned and temporarily outside eligibility when announced.
    dormant = roll._update(hints, {}, links)
    assert len(dormant[key].watch) == 1 and not dormant[key].outstanding
    assert sum(len(link.watch) for link in dormant.values()) == 1
    hints.earlier = hints.actions = observed(book.session)
    hints.panel.catalog.session = book.session
    detached = roll._LINKS.validate_json(roll._LINKS.dump_json(dormant))
    links[key] = links[key].model_copy(update={"watch": roll._update(hints, {}, detached)[key].watch})
    path.write_bytes(current)
    with psycopg.connect(disposable_database, autocommit=True) as db, \
            psycopg.connect(disposable_database, autocommit=True) as collector:
        collector.read_only = True
        pins = init(db)
        with pytest.raises(PlanningRefused, match="announced terms"):
            roll.advance(db, collector, path.parents[1], due=day, **pins)
        assert roll.read(db, **pins).tip.key == pins["origin"]


def test_watch_keeps_conflicting_terms_without_stopping_unrelated_stocks(history):
    _, _, _, panel, links = history
    day = panel.catalog.session
    key = next(iter(links))
    row = dict(id=str(UUID(int=7)), symbol="OTHER", cusip=links[key].cusip, process_date=str(day),
               ex_date=str(day + timedelta(days=1)), rate="1")
    data = roll.source.Retained(panel, None, observed(day, row), observed(day, dict(row, rate="2")), {})
    tracked = roll._update(data, {}, links)
    assert len(tracked[key].watch) == 2 and not tracked[key].outstanding
    assert all(not link.watch for k, link in tracked.items() if k != key)
    settled = SimpleNamespace(panel=SimpleNamespace(catalog=SimpleNamespace(session=day + timedelta(days=1))),
                              earlier=data.actions, actions=None, outstanding={})
    expired = roll._update(settled, {}, tracked)
    assert all("watch" not in link.model_dump() for link in expired.values())


def test_eligible_candidate_preserves_prior_terms_and_clears_watch_when_held(history):
    prior, _, _, panel, links = history
    day = panel.catalog.session
    key = next(iter(links))
    row = dict(id=str(UUID(int=9)), symbol=links[key].asset.ticker, process_date=str(day),
               ex_date=str(day + timedelta(days=5)))
    data = roll.source.Retained(panel, SimpleNamespace(market=SimpleNamespace(securities={})),
                                observed(day, row), observed(prior.signals.session), {})
    active = roll._current(links, panel.catalog.entries)
    tracked = roll._update(data, active, links)
    assert len(tracked[key].watch) == 1
    data.outstanding[key] = tracked[key].watch
    held = roll._update(data, roll._current(tracked, panel.catalog.entries), tracked)
    assert not held[key].watch and held[key].outstanding == tracked[key].watch
    data.outstanding.clear()
    returned = roll._update(data, {}, held)
    assert not returned[key].outstanding and returned[key].watch == tracked[key].watch
