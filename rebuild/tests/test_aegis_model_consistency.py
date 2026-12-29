"""Shadow calculations at exact marginal terms, with synthetic observations only."""

from datetime import timedelta
from decimal import Decimal as D
from fractions import Fraction

import pytest

from stocker_batch import aegis_books as books, aegis_panel as panel
from stocker_batch import aegis_journal, aegis_notices, aegis_receivables, aegis_succession, v3_actions, v3_entries
from test_aegis_actions import MISSING, OTHER, acquired, advance, child
from test_aegis_books import CODE, DAY, KEY, PRIOR, asset, capture, frame, terms
from test_aegis_issuer import CLOSE, Snapshot, sample
from test_aegis_max import am, controller, observation
from test_aegis_receivables import FIRST, SECOND, restart, settle


def reverse(old, shares, *, new_code=CODE, legacy=False):
    seed, obs = frame()
    source = seed["books"][books.MAIN]
    lot, = source.book.holdings
    source.book = source.book.model_copy(update=dict(holdings=(lot.model_copy(update=dict(shares=D(shares))),)))
    split = terms(old_cusip=CODE, new_cusip=new_code, old_rate=D(old), new_rate=D(1))
    del split["cusip"]
    obs.actions = capture(reverse_splits=[split])
    cross = panel.roll(seed, obs, capture(), completed={}, entitlements={},
                       cusips={str(KEY): new_code}, legacy_model=legacy)
    state, _ = advance(seed, cross)
    return restart(state)["books"][books.MAIN].book.holdings[0]


@pytest.mark.parametrize("old", range(2, 21))
@pytest.mark.parametrize("code", (CODE, OTHER))
def test_split_then_stock_exchange_does_not_turn_whole_shares_into_cash(old, code):
    lot = reverse(old, old, new_code=code)
    assert lot.shares == D(1)
    event = v3_actions.Conversion(security_id="S0", delivered="S1", issuer_id="I1",
                                  source_scale="1", ratio="1", residual_price="49")
    settlement = v3_actions.settle((lot,), (), (event,), {"S1": v3_entries.Quote(raw_open=49, signal_open=49)})
    assert settlement.holdings[0].shares == 1 and settlement.close_credit == 0


def test_true_fraction_uses_exact_product_or_requires_review_and_prior_bytes_replay():
    assert reverse(3, "1.5").shares == D(".5")
    with pytest.raises(ValueError):
        reverse(3, 1)
    assert reverse(3, 3, legacy=True).shares < 1


@pytest.mark.parametrize("change", [dict(cash_rate=D(3)), dict(new_rate=D("1.0000000001")),
                                     dict(old_rate=True), dict(new_symbol="OTHER"),
                                     dict(payable_date="none"), dict(new_rate=D("1e11"))])
def test_unknown_or_conflicting_split_terms_cannot_advance_the_owned_book(change):
    seed, obs = frame()
    row = dict(terms(old_rate=D(1), new_rate=D(2)), **change)
    obs.actions = capture(forward_splits=[row])
    with pytest.raises(ValueError):
        panel.roll(seed, obs, capture(), entitlements={})


def stock_exchange(*, due=None, legacy=False, whole=False):
    seed, obs = frame()
    child(seed, obs)
    seed["books"][books.MAIN].book = seed["books"][books.MAIN].book.model_copy(update=dict(cash=D(0)))
    obs.prices.equities["T0"] = MISSING
    row = acquired(acquirer_symbol="T1", acquirer_cusip=OTHER, acquiree_rate=D(1),
                   acquirer_rate=D(2 if whole else ".5"), payable_date=str(due) if due else None)
    del row["rate"]
    obs.actions = capture(stock_mergers=[row])
    cross = panel.roll(seed, obs, capture(), completed={}, entitlements={}, legacy_model=legacy)
    state, close = advance(seed, cross)
    return restart(state), close, row


def test_pure_stock_residual_waits_through_payable_close_and_legacy_replays():
    state, close, _ = stock_exchange(due=FIRST)
    book = state["books"][books.MAIN].book
    assert close.nav == 62.25 and book.cash == 0 and not book.entries
    assert book.claims[0].amount == D("12.25")
    due = settle(book, FIRST, {}, state["receivables"])
    assert due.close_credit == D("12.25") and not due.claims and not due.open_credit
    original, prior, _ = stock_exchange(due=FIRST, legacy=True)
    assert prior == close
    before = original["books"][books.MAIN].book
    assert before.cash == D("12.25") and before.entries and not before.claims
    whole, _, _ = stock_exchange(whole=True)
    assert not whole.get("receivables") and not whole["books"][books.MAIN].book.claims


def test_stock_residual_undated_lock_needs_same_terms_and_cannot_release_twice():
    state, _, row = stock_exchange()
    book = state["books"][books.MAIN].book
    assert settle(book, SECOND, {}, state["receivables"]).close_credit == 0
    prev = capture(stock_mergers=[row])
    now = dict(row, payable_date=str(SECOND))
    for bad in (dict(now, acquirer_rate=D(1)), dict(now, acquirer_symbol="OTHER")):
        with pytest.raises(ValueError):
            aegis_receivables.update(state, prev, capture(stock_mergers=[bad]))
    locks, _, _, _ = aegis_receivables.update(state, prev, capture(stock_mergers=[now]))
    assert settle(book, FIRST, {}, locks).close_credit == 0
    due = settle(book, SECOND, {}, locks)
    assert due.close_credit == D("12.25") and not due.claims
    cleared = book.model_copy(update=dict(claims=due.claims))
    assert settle(cleared, SECOND, {}, {}).close_credit == 0


@pytest.mark.parametrize("change", (True, False))
def test_current_issuer_conflict_requires_verified_succession_even_with_same_figi(monkeypatch, change):
    seed, obs = sample()
    key, item = str(KEY), obs.eligible[KEY]
    seed["assets"][key] = dict(asset(), issuer="SEC_CIK:18", sid=key,
                               figi=[item.decision.composite, item.decision.share_class])
    if change:
        row = terms(old_cusip=CODE, new_cusip=OTHER, old_rate=D(2), new_rate=D(1))
        del row["cusip"]
        obs.actions = capture(reverse_splits=[row])
    ref = Snapshot(observed=CLOSE, source_sha256="b" * 64, adr_sha256=None,
                   rows=(("T0", "NYSE", "0000000019"),), anchors=(("T0", "0000000019"),))

    def run(**kw):
        return panel.roll(seed, obs, capture(), reference=ref, cusips={key: OTHER if change else CODE}, **kw)

    assert run(legacy_model=True).assets[key]["issuer"] == "SEC_CIK:18"
    blocked = run().assets[key]
    assert blocked["issuer"] == "SEC_CIK:18" and blocked["issuer_conflict"] == "SEC_CIK:19"
    assert "issuer_conflict" not in seed["assets"][key]
    universe = {i: asset(i) for i in range(1, 26)}
    universe.update({key: blocked, "other": dict(asset(26), issuer="SEC_CIK:19")})
    assert set(books.ranked(universe, DAY)) == {f"S{i}" for i in range(1, 26)}
    view = dict(assets=universe, prices={}, books={})
    assert aegis_notices.warnings(view, {})["AEGIS_ISSUER_CONFLICT"] == ["T0", "T26"]
    dormant = aegis_notices.dormant(dict(assets={key: blocked}), {})
    assert panel._new(key, item, dormant[key])["issuer_conflict"] == "SEC_CIK:19"
    without = {k: v for k, v in universe.items() if k != key}
    assert "S26" not in books.ranked(without, DAY, dormant)
    alerts = aegis_notices.warnings(dict(view, assets=without, identities=dormant), {})
    assert alerts["AEGIS_ISSUER_CONFLICT"] == ["T26"]
    proof = dict(historical="SEC_CIK:18", current="SEC_CIK:0000000019", security_id=key,
                 verified_open=str(FIRST), effective=str(PRIOR), filing="0000000019-26-000001", ticker="T0",
                 asset_id=key, exchange="NYSE", composite=item.decision.composite, share_class=item.decision.share_class)
    monkeypatch.setattr(aegis_succession, "_lineage", lambda *a: [proof])
    approved = run().assets[key]
    assert approved["issuer"] == "SEC_CIK:18" and approved["issuer_successor"] == "SEC_CIK:19"
    assert "issuer_conflict" not in approved
    universe[key] = approved
    assert "S26" not in books.ranked(universe, DAY)
    for field, invalid in (("asset_id", "other"), ("share_class", "other"), ("verified_open", str(SECOND))):
        old = proof[field]
        proof[field] = invalid
        assert run().assets[key]["issuer_conflict"] == "SEC_CIK:19"
        proof[field] = old


@pytest.mark.parametrize("op,spy,count,gated", [
    (49000.01, 1., 39, False), (49000., 1., 39, False), (48999.99, 1., 40, True),
    (48999.99, .9, 40, False), (48999.99, .90001, 40, True), (48999.99, .89999, 40, False),
])
def test_decimal_margins_for_quorum_and_benchmark_gate(op, spy, count, gated):
    state = controller()
    for _ in range(25):
        state.advance(observation(state))
    day = state.native.session
    state.helpers = tuple(am.Helper(day - timedelta(days=120-i), 60, gaps=(Fraction(0),)*4)
                          for i in range(60))
    frame = observation(state, spy_index=spy)
    marks = {h.start: am.Marks(op=48900. if i < 39 else op if i == 39 else h.nav, nav=h.nav)
             for i, h in enumerate(state.expected(frame.session))}
    r = state.advance(frame.model_copy(update=dict(helpers=marks)))
    assert (r.affected, r.gated, r.target) == (count, gated, .55 if gated else 1.)
    assert sum(aegis_journal._ballot(state, r).values()) == count


def test_exact_sum_across_multiple_sessions():
    voter = am.Helper(PRIOR, 60)
    for opening in (49000., 50500., 49500., 50000., 50000.):
        voter = voter.mark(am.Marks(op=opening, nav=50000.))
    assert sum(voter.gaps) == Fraction(-1, 50)
    assert not voter.affected
