"""A posted action is a verified no-order day, never a reason to submit a broker request."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS

import pytest

from stocker_batch import aegis_delivery as delivery, aegis_paper, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _args, _advance, _following, _latest, _opening, _start
from test_rc1_approval import journal


def test_recheck_announcements_for_newly_required_opening():
    from stocker_batch.planning import PlanningRefused
    from uuid import UUID

    day = date(2027, 1, 4)
    last = date(2026, 12, 31)
    ids = {name: NS(asset_id=UUID(int=k), session=last, symbol=name)
           for k, name in enumerate(("BIL", "AAA"), 1)}
    key = str(ids["AAA"].asset_id)
    notice = dict(fingerprint="a" * 64, due=str(day))
    with pytest.raises(PaperReadBlocked):
        delivery.notices(NS(groups={}), day, ids, {}, {key: [notice]})
    row = dict(symbol="AAA", ex_date="2027-01-01", old_rate=Decimal(1), new_rate=Decimal(2), cusip="037833100")
    terms = NS(groups={"forward_splits": [row]})
    with pytest.raises(PlanningRefused):
        delivery.notices(terms, day, ids, {})
    row.update(ex_date=str(day), cash_rate=Decimal(9))
    with pytest.raises(PaperReadBlocked):
        delivery.notices(terms, day, ids, {"AAA": {"cusip": row["cusip"]}})


def _event(journal, patch, kind, fault=None, *, extra="0", companion=False):
    broker, mandate, close = _start(journal, patch)
    close = _following(broker, close, .55 if fault == "target" else .375)
    _advance(broker, patch)
    day = str(broker.session)
    cash = kind == "cash"
    symbol = "AAA"
    asset = broker.assets[symbol]
    code = "037833100"
    source = dict(id="70aa0836-7590-42c0-ad58-ba4cb3cd1453", process_date=day)
    if cash:
        patch.setattr(delivery, "corroborate", lambda n: delivery.Proof(
            symbol=n.symbol, asset=n.asset, session=str(n.session), cusip=code, principal="50",
            additional=extra, digest="1" * 64))
        row = dict(source, acquiree_symbol=symbol, acquiree_cusip=code, rate=Decimal(50),
                   effective_date=day, payable_date=day)
        groups = {"cash_mergers": [row]}
        if companion:
            groups["cash_dividends"] = [dict(
                id="5966c1ca-75d7-42ec-bbe6-e9ec55cffbcf", symbol=symbol, cusip=code,
                process_date=day, ex_date=day, record_date=None if fault == "record" else day,
                special=True, foreign=False, rate=Decimal("2"))]
    else:
        row = dict(source, symbol=symbol, cusip=code, ex_date=day, old_rate=Decimal(1), new_rate=Decimal(2))
        groups = {"forward_splits": [row]}
    assets = {"A": {"cusip": code if fault != "identifier" else None}}
    terms = delivery.notices(NS(groups=groups), broker.session, close.marks, assets)
    assert len(terms) == 1 and terms[0].kind == ("hold" if fault == "identifier" else kind)
    close = replace(close, notices=terms * (2 if fault == "competing" else 1))
    start = broker.held[symbol]
    if cash:
        del broker.held[symbol]
        broker.cash += start * 50
    else:
        broker.held[symbol] *= 2
    action = dict(id="paper-change", activity_type="MA" if cash else "SPLIT",
                  activity_sub_type="CMA" if cash else "FSPLIT", date=day, status="executed", symbol=symbol,
                  currency="USD", qty=str(-start if cash else start), asset_id=str(asset),
                  net_amount=str(start * 50 if cash else 0))
    if fault == "cash":
        broker.cash += Decimal(".01")
    elif fault == "shares":
        broker.held[symbol] = Decimal(".001")
    elif fault == "adjacent":
        broker.held["BBB"] += 1
    elif fault in action:
        action[fault] = "wrong"
    raw = [] if fault == "absent" else [action]
    patch.setattr(v3_broker, "observe", lambda *a, **kw: replace(
        broker.snapshot(), activity=v3_broker.capture(broker.session, raw)))
    return broker, mandate, close, raw


@pytest.mark.parametrize("kind", ["cash", "split"])
def test_reconcile_verified_delivery_and_recovery_without_any_order(journal, monkeypatch, kind):
    broker, mandate, close, raw = _event(journal, monkeypatch, kind)
    assert _opening(journal, broker, mandate, close)["filled"] == 0
    terms = _latest(journal, broker)[0].saved["proposal"]
    assert not terms["legs"] and terms["account"]["max_delivery"]["notice"]["kind"] == kind
    assert aegis_paper.recover(*_args(journal, broker, mandate, close))["status"] == "verified"
    raw[0]["id"] += "-changed"
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*_args(journal, broker, mandate, close))
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("fault", ["target", "identifier", "competing", "shares", "cash", "adjacent", "absent",
                                   "activity_sub_type", "status", "currency", "net_amount", "symbol", "qty", "asset_id"])
def test_no_unverified_consumption(journal, monkeypatch, fault):
    broker, mandate, close, _ = _event(journal, monkeypatch, "cash", fault)
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    assert len(broker.accepted) == 4


@pytest.mark.parametrize("mode,pending", [
    ("principal", ["dividend"]), ("combined", []), ("separate", []),
    ("removed", ["dividend", "merger"]), ("extra", ["merger"]),
])
def test_every_cash_component_replays_exactly_once(journal, monkeypatch, mode, pending):
    broker, mandate, close, raw = _event(journal, monkeypatch, "cash", extra="2", companion=mode == "separate")
    principal, = raw
    shares = -Decimal(principal["qty"])
    bonus = round(shares * 2, 2)
    if mode in ("removed", "extra"):
        broker.cash -= Decimal(principal["net_amount"])
        principal["net_amount"] = "0"
    if mode == "combined":
        principal["net_amount"] = str(Decimal(principal["net_amount"]) + bonus)
        broker.cash += bonus
    if mode in ("separate", "extra"):
        raw.insert(0, dict(principal, id="second", activity_type="DIV", activity_sub_type="CDIV",
                           net_amount=str(bonus), qty=str(shares)))
        broker.cash += bonus
    recorded = broker.cash
    result = _opening(journal, broker, mandate, close)
    assert result["filled"] == 0 and result.get("pending_payments", 0) == len(pending)
    saved = _latest(journal, broker)[0].saved["proposal"]["account"]
    assert Decimal(saved["cash"]) == recorded
    assert saved["max_delivery"].get("outstanding", []) == pending
    assert [r["kind"] for r in saved.get("max_rights", ())] == pending
    assert all(Decimal(r["shares"]) == shares for r in saved.get("max_rights", ()))
    monkeypatch.setattr(delivery, "corroborate", lambda n: pytest.fail("restart fetched new terms"))
    replay = aegis_paper.recover(*_args(journal, broker, mandate, close))
    assert replay["status"] == "verified" and replay.get("pending_payments", 0) == len(pending)
    assert broker.cash == recorded and len(broker.accepted) == 4


def test_terminal_dividend_requires_same_holders_and_independent_terms(journal, monkeypatch):
    broker, mandate, close, _ = _event(journal, monkeypatch, "cash", companion=True)
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    assert len(broker.accepted) == 4


def test_terminal_dividend_without_record_date_stops(journal, monkeypatch):
    with pytest.raises(ValueError):
        _event(journal, monkeypatch, "cash", "record", extra="2", companion=True)


def test_exact_aggregate_rounding_and_ambiguous_dividend():
    from uuid import UUID

    day = date(2026, 12, 28)
    common = dict(asset=UUID(int=8), symbol="AAA", session=str(day), cusip="037833100")
    term = delivery.Notice(**common, kind="cash", rate="25.75", fingerprint="a"*64, action=UUID(int=5))
    proof = delivery.Proof(**common, principal="25.75", additional="2", digest="b"*64)
    shares = Decimal(".402")
    merger = dict(id="one", symbol="AAA", date=str(day), status="executed", asset_id=str(term.asset),
                  activity_type="MA", activity_sub_type="CMA", currency="USD", qty="-0.402")
    def match(value, *others, prior=()):
        rows = v3_broker.capture(day, [dict(merger, net_amount=value), *others])
        return delivery._match(term, shares, proof, rows, account=UUID(int=9), prior=prior)
    assert match("11.16")[2] == match("11.15")[2] == ()
    with pytest.raises(PaperReadBlocked):
        match("11.17")
    bonus = dict(merger, id="two", activity_type="DIV", qty="0.402", net_amount="0.80")
    assert match("10.35", bonus)[2] == ()
    earlier = delivery._rights(term, shares, proof)["dividend"].model_copy(update={"action": UUID(int=7)})
    with pytest.raises(PaperReadBlocked):
        match("10.35", bonus, prior=(earlier,))
    with pytest.raises(PaperReadBlocked):
        match("10.35", dict(bonus, account_id=str(UUID(int=11))))


@pytest.mark.parametrize("fault", ["future", "unproven", "wrong_id", "part", "twice", "missing", "order"])
def test_component_conflict_stops_without_submission(journal, monkeypatch, fault):
    broker, mandate, close, raw = _event(journal, monkeypatch, "cash", extra="2")
    row, = raw
    if fault == "future":
        row["created_at"] = "2035-01-01T13:00:00+00:00"
    elif fault == "unproven":
        monkeypatch.setattr(delivery, "corroborate", lambda n: None)
    elif fault == "wrong_id":
        row["corporate_action_id"] = "other"
    elif fault == "missing":
        del row["currency"]
    elif fault == "order":
        row["order_id"] = "trade"
    else:
        quantity = -Decimal(row["qty"])
        change = quantity if fault == "part" else 2 * quantity
        row["net_amount"] = str(Decimal(row["net_amount"]) + change)
        broker.cash += change
        if fault == "twice":
            raw.append(dict(row, id="second", activity_type="DIV", qty=str(quantity), net_amount=str(change)))
            broker.cash += change
    with pytest.raises(PaperReadBlocked):
        _opening(journal, broker, mandate, close)
    assert len(broker.accepted) == 4
