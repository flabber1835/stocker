"""Consecutive native RC1 rehearsals with controlled market data and real journals."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
import json
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import rc1_actions, rc1_collect, rc1_prices, rc1_project, rc1_rehearsal as daily
from stocker_batch import rc1_integrity, rc1_restart
from stocker_batch.alpaca_data import PAPER_ORIGIN, action_window
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_rc1_panel import start
from test_v3_feed import CASH, DAY, ID, listing
from test_v3_history import initialize


class Rehearsal:
    def __init__(self, db, dsn, root, monkeypatch, *, extra_listing=False):
        self.db, self.root, self.dsn = db, root, dsn
        self.account = UUID(int=891)
        catalog, prices, verified = start()
        if extra_listing:
            item = catalog.entries[UUID(int=1)]
            key = UUID(int=901)
            asset = item.asset.model_copy(update=dict(asset_id=key, ticker="EXTRA"))
            catalog.entries[key] = replace(item, asset=asset)
            prices.equities["EXTRA"] = prices.equities["A0"]
            verified[key] = asset, prices.sessions[0], catalog.session
        self.catalog, self.day = catalog, catalog.session
        self.original = prices.equities["A0"].bars[-1]
        self.prices = prices
        prices.equities["BIL"] = prices.equities["A0"]
        self.actions = {}
        self.catalogs = {self.day: catalog}
        self.fetch = Mock(side_effect=lambda *a, **kw: self.prices)
        self.observe = Mock(side_effect=lambda dsn, day: self.catalogs[day])
        monkeypatch.setattr(daily.rc1_universe, "observe", self.observe)
        monkeypatch.setattr(rc1_collect.figi_cache, "read", lambda db, day: self.catalogs[day])
        for module in (daily, rc1_collect):
            monkeypatch.setattr(module, "MarketData", Mock())
        monkeypatch.setattr(rc1_prices, "capture", self.fetch)
        monkeypatch.setattr(rc1_actions, "capture", lambda root, src, a, b: rc1_actions.Capture(
            *action_window(a, b), self.actions))
        initialize(db)
        rc1_collect.initialize(db)
        rc1_collect.figi_cache.initialize(db)
        intervals = rc1_collect.Intervals(session=str(self.day), reference="dated", listings={
            key: dict(asset=asset, first=str(first)) for key, (asset, first, _) in verified.items()})
        rc1_collect.collect(self.dsn, root, self.day, self.now(), intervals=intervals)
        self.plan = rc1_project.project(db, self.day, self.account, D("125000"))["plan"]

    def now(self):
        return datetime.combine(self.day, datetime.min.time(), timezone.utc).replace(hour=22)

    def next(self, price="400"):
        prior = self.day
        self.day = closing_calendar(prior).next_session(prior).date()
        self.catalog = replace(self.catalog, session=self.day)
        self.catalogs[self.day] = self.catalog
        bar = self.original.model_copy(update=dict(session=self.day, signal_close=float(price), raw_close=D(price)))
        quote = rc1_prices.Quotes(bars=(bar,), raw_open=price, signal_open=price)
        self.prices = rc1_prices.Prices((self.day,), dict.fromkeys(self.prices.equities, quote),
                                        {prior: 100., self.day: 101.})
        self.actions = {}
        self.directory = {sid: dict(ticker=t, asset_id=sid, issuer_id="SID:" + sid, session=str(self.day),
                                    cusip=t.zfill(9)) for sid, t in self.plan["action_tickers"].items()}
        self.review = dict(session=str(self.day), reference="dated", listings=self.directory,
                           ordinary={}, unresolved=[])

    def run(self, **extra):
        path = self.root / "review.json"
        path.write_text(json.dumps(self.review | extra))
        return daily.run(self.dsn, self.day, str(self.account), self.root, path, now=self.now())

    def close(self):
        result = self.run()
        assert result["status"] == "projected", result
        calls = self.observe.call_count, self.fetch.call_count
        assert self.run() == result
        assert (self.observe.call_count, self.fetch.call_count) == calls
        self.plan = rc1_project.project(self.db, self.day, self.account)["plan"]
        assert self.plan["measurement_state"]["session"] == str(self.day)
        return self.plan["target_core_exposure"]

    def cash(self):
        return self.db.execute("SELECT balance FROM stocker_sim.cash").fetchone()[0]


@pytest.fixture
def rehearsal(disposable_database, tmp_path, monkeypatch):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch)
        r.next()
        assert r.close() == "1"
        assert len(r.plan["shadow_book"]["holdings"]) == 20
        yield r


def test_claim_replay_rejects_orphans_before_opening_and_publication(rehearsal, monkeypatch):
    r = rehearsal
    assert restart(r)["status"] == "ready"
    clock = Mock()
    clock.now.return_value = r.now()
    monkeypatch.setattr(rc1_restart, "datetime", clock)
    rc1_restart.verify_backup(r.db, r.account, r.day, r.day)
    r.db.execute("""
        INSERT INTO stocker_sim.claims (action_id, security_id, amount, payable)
        VALUES (%s, 'orphan', 1, %s)
    """, (ID, r.day))
    assert restart(r)["reason"] == "RC1_RESTART_CONFLICT"
    with pytest.raises(PlanningRefused) as refused:
        rc1_restart.verify_backup(r.db, r.account, r.day, r.day)
    assert refused.value.reason == "RC1_RESTART_CONFLICT"
    with pytest.raises(PlanningRefused) as refused:
        rc1_project.project(r.db, r.day, r.account)
    assert refused.value.reason == "RC1_RESTART_CONFLICT"
    r.next()
    assert r.run()["reason"] == "RC1_RESTART_CONFLICT"
    assert r.db.execute("SELECT count(*) FROM stocker_rebuild.rc1_rehearsal").fetchone() == (1,)


def restart(r):
    return rc1_restart.recover(r.dsn, r.root, r.account, r.day, now=r.now())


@pytest.mark.parametrize("source,target", [("BIL", None), ("BIL", "A"), ("A", "BIL")])
def test_replay_rejects_bill_as_a_merger_party(source, target):
    terms = dict(kind="cash", security_id=source, cash_per_share="2")
    if target:
        successor = listing(ticker=target)
        terms.update(kind="conversion", delivered=target, issuer_id=successor.issuer_id,
                     source_scale="1", ratio="1", residual_price="400")
    review = dict(reference="dated", effective=str(DAY), terms=terms)
    if target:
        review["successor"] = successor.model_dump(mode="json")
    term = rc1_integrity._Term.model_validate(dict(action=ID, event=terms, payable=str(DAY)))
    with pytest.raises(PlanningRefused) as refused:
        rc1_integrity._reviewed_deals(DAY, dict(reviews=[review], listings={}), {source: term}, {})
    assert refused.value.reason == "RC1_RESTART_CONFLICT"


def test_replay_rejects_bill_identity_transition():
    prior = listing(DAY.replace(day=23), ticker="BIL").model_dump(mode="json")
    current = listing(ticker="BIL", asset_id=UUID(int=8), cusip="998877665").model_dump(mode="json")
    change = dict(provider_id=ID, security_id="BIL", previous=prior, current=current,
                  reference="confirmed split", ratio="0.1")
    term = rc1_integrity._Term.model_validate(dict(
        action=ID, event=dict(kind="split", security_id="BIL", ratio="0.1"), payable=None))
    evidence = dict(listings={"BIL": current}, split_changes=[change])
    with pytest.raises(PlanningRefused) as refused:
        rc1_integrity._reviewed_splits(DAY, evidence, {"BIL": term}, {"BIL": prior})
    assert refused.value.reason == "RC1_RESTART_CONFLICT"


def test_bill_claim_requires_one_original_reviewed_rate():
    def term(identifier, rate):
        event = dict(kind="dividend", security_id="BIL", source=identifier, per_share=rate)
        return dict(action=identifier, event=event, payable=str(DAY))

    def replay(*terms):
        db = Mock()
        db.execute.return_value = [(UUID(t["action"]), "plan") for t in terms]
        ledger = rc1_integrity._Claims(db)
        evidence = dict(events=[], terms=terms, listings={"BIL": listing(ticker="BIL").model_dump(mode="json")},
                        distributions=dict(reference="review", session=str(DAY), unresolved=[],
                                           ordinary={"BIL": dict(per_share="0.57", payable=str(DAY))}))
        ledger.opening(DAY, "plan", evidence, [], {"BIL": D(2)}, scheduled=True)
        return ledger.expected[UUID(ID)].amount

    original = term(ID, "0.57")
    assert replay(original) == D("1.14")
    with pytest.raises(PlanningRefused):
        replay(term(ID, "0.59"))
    with pytest.raises(PlanningRefused):
        replay(term(str(UUID(int=9)), "0.57"), original)


def test_claim_and_term_cannot_disagree_with_original_distribution_review(rehearsal):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    payable = "2026-12-11"
    r.actions = {"cash_dividends": [dict(CASH, symbol=item["ticker"], cusip=item["cusip"], rate=D("0.4395"),
                                         ex_date=str(r.day), process_date=payable, payable_date=payable)]}
    r.review["ordinary"][sid] = dict(per_share="0.4395", payable=payable)
    r.close()
    assert restart(r)["status"] == "ready"
    # A shifted date still agrees with the claim and the stock event has no date.
    with r.db.transaction(force_rollback=True):
        assert r.db.execute("UPDATE stocker_sim.claims SET payable=payable+1").rowcount == 1
        assert r.db.execute("""
            UPDATE stocker_sim.opening_actions
            SET evidence=jsonb_set(evidence, '{terms,0,payable}', to_jsonb('2026-12-12'::text))
            WHERE session=%s
        """, (r.day,)).rowcount == 1
        with pytest.raises(PlanningRefused) as refused:
            rc1_project.project(r.db, r.day, r.account)
        assert refused.value.reason == "RC1_RESTART_CONFLICT"
    r.db.execute("UPDATE stocker_sim.opening_actions SET evidence=evidence-'distributions' WHERE session=%s", (r.day,))
    assert restart(r)["reason"] == "RC1_RESTART_CONFLICT"


@pytest.mark.parametrize("ordinary", [False, True])
def test_untyped_historical_dividend_is_still_exact_only(rehearsal, ordinary):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    payable = "2026-12-11"
    r.actions = {"cash_dividends": [dict(CASH, symbol=item["ticker"], cusip=item["cusip"], rate=D("0.4395"),
                                         ex_date=str(r.day), process_date=payable, payable_date=payable)]}
    r.review["ordinary"][sid] = dict(per_share="0.4395", payable=payable)
    r.close()
    r.db.execute("""UPDATE stocker_sim.opening_actions
                    SET evidence=evidence #- '{terms,0,acquisition}' WHERE session=%s""", (r.day,))
    amount, = r.db.execute("UPDATE stocker_sim.claims SET ordinary_dividend=false RETURNING amount").fetchone()
    assert amount != D("6.87") and restart(r)["status"] == "ready"
    if ordinary:
        # #807-811 could record a true flag with exactly these old terms.
        r.db.execute("UPDATE stocker_sim.claims SET ordinary_dividend=true")
    r.next()
    posting = dict(account=str(r.account), session=payable, action_id=ID, activity_id="exact", security_id=sid,
                   amount=str(amount), balance=str(amount), status="posted")
    r.review["settlement"] = {"postings": [posting]}
    r.close()
    assert restart(r)["status"] == "ready" and r.cash() == amount
    r.db.execute("""UPDATE stocker_sim.opening_actions
                    SET evidence=jsonb_set(evidence, '{postings,0}', %s::jsonb) WHERE session=%s""",
                 (json.dumps(dict(posting, amount="6.87", balance="6.87")), r.day))
    r.db.execute("UPDATE stocker_sim.cash SET balance=6.87")
    # Match the new cash in the mark so that only the payment check can reject this history.
    r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+6.87-%s WHERE session=%s", (amount, r.day))
    assert restart(r)["reason"] == "RC1_RESTART_CONFLICT"
    with pytest.raises(PlanningRefused):
        rc1_project.project(r.db, r.day, r.account)


def test_claim_replay_preserves_unpaid_terms_and_prevents_double_payment(rehearsal):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    payable = "2026-12-11"
    r.actions = {"cash_dividends": [dict(CASH, symbol=item["ticker"], cusip=item["cusip"], rate=D("0.4395"),
                                         ex_date=str(r.day), process_date=payable, payable_date=payable)]}
    r.review["ordinary"][sid] = dict(per_share="0.4395", payable=payable)
    r.close()
    assert restart(r)["status"] == "ready"
    for mutation in ("DELETE FROM stocker_sim.claims", "UPDATE stocker_sim.claims SET amount=1",
                     "UPDATE stocker_sim.claims SET security_id='other'",
                     "UPDATE stocker_sim.claims SET ordinary_dividend=false",
                     "UPDATE stocker_sim.claims SET payable=payable+1",
                     "UPDATE stocker_sim.claims SET activity_id='early'"):
        with r.db.transaction(force_rollback=True):
            r.db.execute(mutation)
            with pytest.raises(PlanningRefused) as refused:
                rc1_project.project(r.db, r.day, r.account)
            assert refused.value.reason == "RC1_RESTART_CONFLICT", mutation

    r.next()
    posting = dict(account=str(r.account), session=payable, action_id=ID, activity_id="p1", security_id=sid,
                   amount="6.87", balance="6.87", status="posted")
    r.review["settlement"] = {"postings": [posting]}
    r.close()
    assert restart(r)["status"] == "ready"
    assert r.cash() == D("6.87")
    # Even matching cash and the last paid marker cannot justify replaying a
    # second credit for the same action under a different payment identity.
    with r.db.transaction(force_rollback=True):
        r.db.execute("""
            UPDATE stocker_sim.opening_actions
            SET evidence = jsonb_set(evidence, '{postings,1}', %s::jsonb)
            WHERE session=%s
        """, (json.dumps(dict(posting, activity_id="p2", balance="13.74")), r.day))
        r.db.execute("UPDATE stocker_sim.cash SET balance=13.74")
        r.db.execute("UPDATE stocker_sim.claims SET activity_id='p2'")
        with pytest.raises(PlanningRefused) as refused:
            rc1_project.project(r.db, r.day, r.account)
        assert refused.value.reason == "RC1_RESTART_CONFLICT"
    with r.db.transaction(force_rollback=True):
        r.db.execute("""
            UPDATE stocker_sim.opening_actions SET evidence=jsonb_set(evidence, '{terms}', 'null')
            WHERE session=%s
        """, (r.day,))
        with pytest.raises(PlanningRefused) as refused:
            rc1_project.project(r.db, r.day, r.account)
        assert refused.value.reason == "RC1_RESTART_CONFLICT"
    r.db.execute("UPDATE stocker_sim.claims SET activity_id=NULL")
    assert restart(r)["reason"] == "RC1_RESTART_CONFLICT"
    r.next()
    r.review["settlement"] = {"postings": [dict(posting, session=str(r.day), balance="13.74")]}
    assert r.run()["reason"] == "RC1_RESTART_CONFLICT"
    assert r.cash() == D("6.87")
    assert r.db.execute("SELECT activity_id FROM stocker_sim.claims").fetchone() == (None,)
    assert not r.db.execute("SELECT 1 FROM stocker_sim.opening_actions WHERE session=%s", (r.day,)).fetchone()


def test_penny_payment_survives_interruption_and_native_sentinel_resizes(rehearsal, monkeypatch):
    r = rehearsal
    r.next()
    sid, item = next(iter(r.directory.items()))
    payable = "2026-12-11"
    r.actions = {"cash_dividends": [dict(CASH, symbol=item["ticker"], cusip=item["cusip"], rate=D("0.4395"),
                                         ex_date=str(r.day), process_date=payable, payable_date=payable)]}
    r.review["ordinary"][sid] = dict(per_share="0.4395", payable=payable)
    assert r.close() == "1"
    assert r.cash() == 0
    assert r.db.execute("SELECT amount FROM stocker_sim.claims").fetchone() == (D("6.8671875"),)
    r.next("320")
    posting = dict(account=str(r.account), session=payable, action_id=ID, activity_id="p1", security_id=sid,
                   amount="6.87", balance="6.87", status="posted")
    with monkeypatch.context() as crash:
        crash.setattr(daily.execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert r.run(settlement={"postings": [posting]})["reason"] == "RC1_OPENING_UNRESOLVED"
    assert r.cash() == D("6.87")
    assert r.run()["status"] == "blocked"
    assert r.run(settlement={"postings": [posting | {"activity_id": "other"}]})["status"] == "blocked"
    r.review["settlement"] = {"postings": [posting]}
    assert r.close() == "0.55"
    assert r.cash() == D("6.87")
    r.next("320")
    assert r.close() == "0.55"
    assert r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id='BIL'").fetchone()[0] > 0
    assert len(r.plan["measurement_state"]["navs"]) == 5
    assert r.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (41,)


def _reject_opening_change(r, **changes):
    with r.db.transaction(force_rollback=True):
        assert r.db.execute("""
            UPDATE stocker_sim.opening_actions SET evidence=evidence || %s::jsonb WHERE session=%s
        """, (json.dumps(changes), r.day)).rowcount == 1
        with pytest.raises(PlanningRefused) as refused:
            rc1_integrity.verify_current(r.db, r.account)
        assert refused.value.reason == "RC1_RESTART_CONFLICT"


def test_reviewed_split_continues_native_prices_orders_and_sentinel(rehearsal):
    r = rehearsal
    sid, ticker = next(iter(r.plan["action_tickers"].items()))
    previous, old, new = r.directory[sid], UUID(sid), UUID(int=903)
    r.next()
    catalog = r.catalog
    entries = catalog.entries.copy()
    prior = entries.pop(old)
    asset = prior.asset.model_copy(update={"asset_id": new})
    entries[new] = replace(prior, asset=asset, since=r.day, observed=r.day)
    r.catalog = r.catalogs[r.day] = replace(catalog, entries=entries)
    current = r.directory[sid] | dict(asset_id=str(new), cusip="998877665")
    r.directory[sid] = current
    r.actions = {"reverse_splits": [dict(id=ID, symbol=ticker, old_cusip=previous["cusip"],
                                        new_cusip=current["cusip"], old_rate=D(10), new_rate=D(1),
                                        ex_date=str(r.day), process_date=str(r.day))]}
    move = dict(account=str(r.account), action_id=ID, security_id=sid, session=str(r.day),
                before="15.625", after="1.5625", status="confirmed")
    change = dict(provider_id=ID, security_id=sid, previous=previous, current=current,
                  reference="confirmed split", ratio="0.1")
    assert r.run(settlement=dict(movements=[move]))["status"] == "blocked"
    r.review["settlement"] = dict(movements=[move], split_changes=[change])

    def price_and_close():
        raw = r.prices.equities[ticker]
        bar = raw.bars[-1].model_copy(update=dict(raw_close=D(4000), signal_close=4000.))
        r.prices.equities[ticker] = raw.model_copy(update=dict(bars=(bar,), raw_open=D(4000), signal_open=D(4000)))
        assert r.close() == "1"
        assert r.plan["action_tickers"][sid] == ticker and str(new) not in r.plan["action_tickers"]
        assert r.plan["measurement_state"]["prices"][sid] == 400.
        assert r.plan["measurement_state"]["navs"][-1] == r.plan["measurement_state"]["navs"][-2]
        assert r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s",
                            (sid,)).fetchone() == (D("1.5625"),)

    price_and_close()
    _reject_opening_change(r, movements=[dict(move, action_id=str(UUID(int=505)))])
    _reject_opening_change(r, split_changes=[dict(change, ratio="0.2")])
    _reject_opening_change(r, split_changes=[])
    with r.db.transaction(force_rollback=True):
        assert r.db.execute("""
            UPDATE stocker_sim.opening_actions SET evidence=evidence #- ARRAY['listings', %s]
            WHERE session=%s
        """, (sid, previous["session"])).rowcount == 1
        with pytest.raises(PlanningRefused) as refused:
            rc1_integrity.verify_current(r.db, r.account)
        assert refused.value.reason == "RC1_RESTART_CONFLICT"
    _reject_opening_change(r, split_changes=[dict(change, previous=dict(previous, cusip="100000001"))])
    _reject_opening_change(r, split_changes=[dict(change, current=dict(current, asset_id=str(old)))])
    # Matching cash, shares and equity cannot establish a missing or wrong split.
    with r.db.transaction(force_rollback=True):
        r.db.execute("UPDATE stocker_sim.positions SET shares=15.625 WHERE security_id=%s", (sid,))
        r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+56250 WHERE session=%s", (r.day,))
        _reject_opening_change(r, movements=[])
        _reject_opening_change(r, movements=[dict(move, after="15.625")])
    from stocker_batch import rc1_targets

    symbols = r.plan["action_tickers"]
    assets = {t: UUID(k) for k, t in symbols.items()} | {"BIL": UUID(int=902), ticker: new}
    balances = {symbols[k]: str(q) for k, q in r.db.execute("SELECT security_id, shares FROM stocker_sim.positions")}
    account = rc1_targets.Account(account=UUID(int=888), session=r.plan["target_session"], prior_equity="125000",
                                  cash="0", balances=balances, assets=assets, quotes={})
    assert rc1_targets.propose(r.db, r.day, account)["legs"] == []
    for wrong in (old, UUID(int=999)):
        with pytest.raises(PlanningRefused):
            rc1_targets.propose(r.db, r.day, account.model_copy(update=dict(assets=assets | {ticker: wrong})))
    prior_capture = r.actions
    r.next()
    r.actions = prior_capture
    r.directory[sid] = current | {"session": str(r.day)}
    price_and_close()
    assert r.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)


def _held_successor(r):
    r.next()
    prior = r.plan["measurement_state"]
    source, target = sorted(r.directory.keys() & prior["prices"].keys())[:2]
    old, new = r.directory[source], r.directory[target]
    entries = r.catalog.entries.copy()
    del entries[UUID(source)]
    r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=entries)
    del r.prices.equities[old["ticker"]]
    row = dict(id=ID, effective_date=str(r.day), process_date=str(r.day),
               acquiree_symbol=old["ticker"], acquiree_cusip=old["cusip"], acquiree_rate=D(1),
               acquirer_symbol=new["ticker"], acquirer_cusip=new["cusip"], acquirer_rate=D(1), cash_rate=D(2))
    r.actions = {"stock_and_cash_mergers": [row]}
    terms = dict(kind="conversion", security_id=source, delivered=target, ratio="1",
                 issuer_id=new["issuer_id"], source_scale="1", cash_per_share="2", residual_price="400")
    deal = dict(effective=str(r.day), reference="reviewed terms", successor=new, terms=terms)
    move = dict(account=str(r.account), security_id=source, session=str(r.day), action_id=ID,
                before="15.625", after="0", status="confirmed",
                delivery=dict(security_id=target, before="15.625", shares="15", after="30.625"))
    assert r.run()["status"] == "blocked"
    wrong = deal | {"terms": terms | {"source_scale": "2"}}
    assert r.run(settlement=dict(reviews=[wrong], movements=[move]))["status"] == "blocked"
    assert dict(r.db.execute("SELECT security_id, shares FROM stocker_sim.positions WHERE security_id IN (%s,%s)",
                             (source, target))) == {source: D("15.625"), target: D("15.625")}
    r.review["settlement"] = dict(reviews=[deal], movements=[move])
    return prior, source, target, new, row, terms, deal, move


def test_interrupted_merger_requires_pinned_payable(rehearsal, monkeypatch):
    from stocker_batch import execution, v3_feed

    r = rehearsal
    _, _, _, _, row, *_ = _held_successor(r)
    due = r.day.replace(day=16)
    assert due > r.day
    row["payable_date"] = str(due)
    with monkeypatch.context() as crash:
        crash.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"

    review = v3_feed.DistributionReview.model_validate({k: v for k, v in r.review.items() if k != "settlement"})
    settlement = daily.Settlement.model_validate(r.review["settlement"])

    def assess():
        rc1_restart._inspect(r.db, r.root, r.day, review, settlement, first=True, backup=True)

    assess()
    for payable in (r.day, due):
        assert r.db.execute("UPDATE stocker_sim.claims SET payable=%s WHERE action_id=%s",
                            (payable, ID)).rowcount == 1
        assert r.db.execute("""
            UPDATE stocker_sim.opening_actions
            SET evidence=jsonb_set(evidence,'{terms,0,payable}',to_jsonb(%s::text)) WHERE session=%s
        """, (str(payable), r.day)).rowcount == 1
        if payable == r.day:
            with pytest.raises(PlanningRefused) as refused:
                assess()
            assert refused.value.reason == "RC1_RESTART_CONFLICT"
            with monkeypatch.context() as guarded:
                simulated = Mock(return_value={"status": "unknown"})
                guarded.setattr(execution, "run_simulated_open", simulated)
                assert r.run()["reason"] == "RC1_RESTART_CONFLICT"
                simulated.assert_not_called()
            assert r.cash() == 0
    assess()
    assert r.close() == "1"
    assert r.cash() == 0


def test_held_successor_uses_its_own_history_and_source_leaves_leadership_once(rehearsal):
    r = rehearsal
    prior, source, target, new, row, terms, deal, move = _held_successor(r)
    assert r.close() == "1"
    state = r.plan["measurement_state"]
    assert source not in state["prices"] and source not in r.plan["action_tickers"]
    # One of 25 departing leaders earned $2 plus one $400 share, independent of account rounding.
    assert state["levels"][-1] == pytest.approx(prior["levels"][-1] * (1 + 2 / 400 / 25))
    assert sum(h["security_id"] == target for h in r.plan["shadow_book"]["holdings"]) == 2
    assert r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s",
                        (target,)).fetchone() == (D("30.625"),)
    _reject_opening_change(r, reviews=[])
    _reject_opening_change(r, reviews=[dict(deal, terms=dict(terms, source_scale="2"))])
    other = dict(new, asset_id=str(UUID(int=907)))
    _reject_opening_change(r, successors={})
    _reject_opening_change(r, successors={target: other})
    _reject_opening_change(r, successors={target: other}, reviews=[dict(deal, successor=other)])
    with r.db.transaction(force_rollback=True):
        # A balanced extra share is still inconsistent with floor delivery.
        r.db.execute("UPDATE stocker_sim.positions SET shares=shares+1 WHERE security_id=%s", (target,))
        r.db.execute("UPDATE stocker_sim.closing_equity SET equity=equity+400 WHERE session=%s", (r.day,))
        extra = dict(move["delivery"], shares="16", after="31.625")
        _reject_opening_change(r, movements=[dict(move, delivery=extra)])
    assert r.cash() == 0
    overlap = r.actions
    r.next()
    r.actions = overlap
    payment = dict(account=str(r.account), session=str(r.day), action_id=ID, activity_id="merged",
                   security_id=source, amount="281.25", balance="281.25", status="posted")
    r.review["settlement"] = dict(postings=[payment])
    assert r.close() == "1"
    assert r.plan["measurement_state"]["levels"][-1] == state["levels"][-1]
    assert r.cash() == D("281.25")
    assert r.db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
    r.next()
    r.actions = {"stock_and_cash_mergers": [row | {"cash_rate": D(3)}]}
    assert r.run()["reason"] == "RC1_PRIOR_ACTION_CONFLICT"


def automatic_exchange(r, rows, reviews, attempt):
    for row in rows:
        row["payable_date"] = str(r.day)
    unresolved = "RC1_LEADER_EXCHANGE_UNRESOLVED"
    lookup = daily.MarketData.return_value._get_json
    for change in (dict(payable_date="2027-01-01"), dict(process_date="2026-12-01"),
                   dict(cash_rate=D(1)), dict(acquirer_rate=D(2)), dict(acquirer_symbol="MISSING")):
        assert attempt([], [rows[0] | change, rows[1]]) == unresolved
    inbound = rows[1] | dict(id=ID, acquiree_symbol="OTHER")
    assert attempt([], [*rows, inbound]) == unresolved
    assert attempt(reviews[:1], rows) == unresolved
    lookup.assert_not_called()

    directory = {}
    for review in reviews:
        for side, status in (("source", "inactive"), ("successor", "active")):
            item = review[side]
            directory["/v2/assets/" + item["cusip"]] = {
                "id": item["asset_id"], "class": "us_equity", "symbol": item["ticker"], "status": status}

    def read(origin, path, params):
        assert origin == PAPER_ORIGIN and not params
        return directory[path]

    lookup.side_effect = read
    for path, good in directory.items():
        for change in (dict(id=ID), dict(symbol="WRONG"), dict(status="unknown"), {"class": "crypto"},
                       dict(error="partial"), dict(errors=[])):
            directory[path] = good | change
            assert attempt([], rows) == unresolved
        directory[path] = good
    lookup.reset_mock()
    return lookup


@pytest.mark.parametrize("automatic", [True, False])
@pytest.mark.parametrize("reuse_symbol", [True, False])
def test_two_unheld_leaders_exchange_into_one_new_listing_across_restart(
        disposable_database, tmp_path, monkeypatch, reuse_symbol, automatic):
    with psycopg.connect(disposable_database, autocommit=True) as db:
        r = Rehearsal(db, disposable_database, tmp_path, monkeypatch, extra_listing=True)
        r.next()
        assert r.close() == "1"
        yesterday = str(r.day)
        nav = r.plan["shadow_nav"]
        prior = r.plan["measurement_state"]
        retiring = sorted(prior["prices"].keys() - r.plan["action_tickers"].keys())[:2]
        r.next()
        entries = r.catalog.entries.copy()
        sources = [entries.pop(UUID(sid)) for sid in retiring]
        key = UUID(int=902)
        original = sources[0].asset.ticker
        ticker = original if reuse_symbol else "NEW"
        successor = sources[0].asset.model_copy(update={"asset_id": key, "ticker": ticker})
        entries[key] = replace(sources[0], asset=successor, since=r.day, observed=r.day)
        r.catalog = r.catalogs[r.day] = replace(r.catalog, entries=entries)
        del r.prices.equities[sources[1].asset.ticker]
        target = dict(asset_id=str(key), ticker=ticker, issuer_id="SID:" + str(key),
                      session=str(r.day), cusip="000000111")
        quote = r.prices.equities.pop(original)
        bar = quote.bars[-1].model_copy(update=dict(raw_close=D(440), signal_close=440.))
        r.prices.equities[ticker] = quote.model_copy(update=dict(bars=(bar,)))
        reviews, rows = [], []
        for i, item in enumerate(sources):
            sid = retiring[i]
            event = str(UUID(int=910 + i))
            src = dict(asset_id=sid, ticker=item.asset.ticker, session=yesterday, issuer_id="SID:" + sid,
                       cusip=("000000222", "000000333")[i])
            reviews.append(dict(source=src, successor=target, provider_id=event, reference="1:1 exchange"))
            rows.append(dict(id=event, process_date=str(r.day), effective_date=str(r.day),
                             acquiree_symbol=src["ticker"], acquiree_cusip=src["cusip"], acquiree_rate=D(1),
                             acquirer_symbol=ticker, acquirer_cusip=target["cusip"], acquirer_rate=D(1)))
        def attempt(evidence, actions):
            r.actions = dict(stock_mergers=actions)
            result = r.run(settlement=dict(leader_exchanges=evidence))
            return result["reason"]

        for bad in ([], reviews[:1], reviews[:1] * 2):
            assert attempt(bad, rows) == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        wrong = target | dict(asset_id=str(UUID(int=930)))
        assert attempt([reviews[0] | dict(successor=wrong), reviews[1]], rows) == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        for change in (dict(id=ID), dict(acquirer_rate=D(2)), dict(acquiree_cusip="999999999"),
                       dict(acquirer_cusip="888888888"), dict(effective_date=yesterday), dict(cash_rate=D(1))):
            assert attempt(reviews, [rows[0] | change, rows[1]]) == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        assert attempt(reviews, [*rows, rows[0] | dict(id=ID)]) == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        r.prices.equities[ticker] = quote.model_copy(update=dict(bars=(None,)))
        assert attempt(reviews, rows) == "RC1_LEADER_EXCHANGE_UNRESOLVED"
        assert db.execute("SELECT count(*) FROM stocker_rebuild.rc1_rehearsal").fetchone() == (1,)
        r.prices.equities[ticker] = quote.model_copy(update=dict(bars=(bar,)))
        if automatic:
            monkeypatch.setattr(daily.rc1_leaders, "datetime", Mock(now=Mock(return_value=r.now())))
            lookup = automatic_exchange(r, rows, reviews, attempt)
        with monkeypatch.context() as crash:
            crash.setattr(daily.execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
            assert attempt([] if automatic else reviews, rows) == "RC1_OPENING_UNRESOLVED"
        saved, = db.execute("SELECT leader_confirmation FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                            (r.day,)).fetchone()
        if automatic:
            assert lookup.call_count == 3
            lookup.side_effect = AssertionError
            assert datetime.fromisoformat(saved["confirmed_at"]).tzinfo == timezone.utc
            assert [{k: v for k, v in row.items() if k != "reference"} for row in saved["exchanges"]] == [
                {k: v for k, v in row.items() if k != "reference"} for row in reviews]
            assert r.run(settlement=dict(leader_exchanges=reviews))["status"] == "blocked"
        else:
            assert saved is None
            assert r.run()["status"] == "blocked"
            r.review["settlement"] = dict(leader_exchanges=reviews)
        assert r.close() == "1"
        state = r.plan["measurement_state"]
        assert state["levels"][-1] == pytest.approx(prior["levels"][-1] * (1 + 2 * .1 / 25))
        assert not set(state["prices"]).intersection([*retiring, str(key)])
        assert r.plan["shadow_nav"] == nav and r.cash() == 0
        r.next()
        r.actions = dict(stock_mergers=rows)
        assert r.close() == "1"
        assert r.plan["measurement_state"]["levels"][-1] == state["levels"][-1]
        assert db.execute("SELECT count(*) FROM stocker_sim.fills").fetchone() == (20,)
