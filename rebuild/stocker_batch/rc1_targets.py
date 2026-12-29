"""Translate a verified RC1 projection into proposed PAPER account legs."""

from datetime import date
from decimal import Decimal
import json
from math import isfinite
from uuid import UUID

from pydantic import Field, StrictBool

from . import rc1_admission, rc1_funding, v3_allocation, v3_batch, v3_cycle, v3_history
from .alpaca_paper import ClosingEquity
from .aegis_delivery import Delivery
from .aegis_payments import Right
from .paper_orders import valid_paper_symbol
from .planning import Contract, PlanningRefused, Positive, Session, ShadowCash, decimal_text
from .ranking import Name
from .rc1_migration import Inventory
from .rc1_opening_cash import OptionalReview
from .v3_allocation import BILL
from .wealth_v3 import Book


class Account(Contract):
    account: UUID
    session: Session
    prior_equity: ClosingEquity
    reduce_only: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    recover_from: Session | None = Field(default=None, exclude_if=lambda value: value is None)
    cash_review: OptionalReview = None
    migration: Inventory | None = Field(default=None, exclude_if=lambda value: value is None)
    cash: ShadowCash
    assets: dict[Name, UUID]
    balances: dict[Name, Positive]
    quotes: dict[Name, Positive]
    price_session: Session | None = Field(default=None, exclude_if=lambda value: value is None)
    fractional_history: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    max_delivery: Delivery | None = Field(default=None, exclude_if=lambda value: value is None)
    max_rights: tuple[Right, ...] = Field(default=(), exclude_if=lambda value: not value)


def needs_prices(plan, history):
    return plan["resize_snapshot"] is not None or bool(plan["shadow_book"]["entries"]) or history is not None


def _invalid():
    return PlanningRefused("RC1_ACCOUNT_TARGETS_UNRESOLVED", "Confirm account scope and prior positions")


def _symbols(plan, account, identities):
    symbols = plan["action_tickers"] | {BILL: BILL}
    if account.migration:
        account.migration.confirm(plan, account)
        by_id = {str(uid): name for name, uid in account.assets.items()}
        for sid, uid in identities.items():
            if sid not in symbols:
                if by_id.get(uid) not in account.balances:
                    raise _invalid()
                symbols[sid] = by_id[uid]
    if (not account.account.int or plan["target_session"] != str(account.session)
            or plan.get("deferred") or BILL in plan["action_tickers"]
            or len(set(symbols.values())) != len(symbols) or set(symbols.values()) != account.assets.keys()
            or any(not valid_paper_symbol(t) for t in symbols.values())
            or len(set(account.assets.values())) != len(symbols) or not all(v.int for v in account.assets.values())
            or any(str(account.assets[t]) != identities.get(sid, sid) for sid, t in plan["action_tickers"].items())
            or not account.balances.keys() <= account.assets.keys()):
        raise _invalid()
    return symbols


def _fractional(plan, account, identities, missing):
    from . import rc1_fractional_continuation, rc1_fractional_history, rc1_fractional_targets

    symbols = _symbols(plan, account, identities)
    history = account.fractional_history
    try:
        owners = rc1_fractional_continuation.ownership(plan, account.assets)
        carry = rc1_fractional_history.carried(history, owners, plan["target_core_exposure"])
    except (TypeError, ValueError, KeyError, ArithmeticError):
        raise _invalid() from None
    positions = {sid for sid, name in symbols.items() if name in account.balances}
    book = Book.model_validate(plan["shadow_book"])
    held = {lot.security_id for lot in book.holdings}
    omitted = set()
    outside = positions - held - {BILL} if account.migration else set()
    if "formation" in plan:
        if history is not None:
            raise _invalid()
    else:
        prior = plan["prior_exposure"]
        expected = (held if prior else set()) | ({BILL} if prior < 1 else set())
        if history and Decimal(history["exposure"]) != prior:
            raise _invalid()
        for sid in expected - positions - carry.keys():
            name = symbols[sid]
            asset = str(account.assets[name])
            # An unfunded holding may exit or be resized before it ever owns a share.
            if history and name in history["remaining"]:
                previous = history["ownership"][name]
                if (previous["asset_id"] != asset or previous["security_id"] != sid
                        or plan["resize_snapshot"] is None and name in owners):
                    raise _invalid()
            elif sid == BILL:
                raise _invalid()
            else:
                missing[name] = asset  # Requires an exact prior issuer omission under lock.
            omitted.add(sid)
    return rc1_fractional_targets.build(plan, account, symbols, carry=carry, omitted=omitted,
                                        reviewed_outside=outside)


def _size(plan, account, *, identities=None, carry=None):
    symbols = _symbols(plan, account, {} if identities is None else identities)
    book = Book.model_validate(plan["shadow_book"])
    target = Decimal(plan["target_core_exposure"])
    prior = plan["prior_exposure"]
    balances = {sid: account.balances[t] for sid, t in symbols.items() if t in account.balances}
    held = {lot.security_id for lot in book.holdings} if prior else set()
    reviewed = frozenset()
    if account.migration:
        reviewed = frozenset(balances.keys() - {h.security_id for h in book.holdings} - {BILL})
    elif "formation" in plan:
        if balances or account.prior_equity != account.cash or account.cash != Decimal(plan["formation"]["cash"]):
            raise _invalid()
    elif (balances.keys() - {BILL} - held or (prior == 1 and BILL in balances)
          or (prior < 1 and BILL not in balances)):
        raise _invalid()
    elif missing := held - balances.keys():
        if carry is None or missing - symbols.keys():
            raise _invalid()
        # Only a proposal awaiting a separate journal check can contain an omission.
        carry.update({symbols[s]: str(account.assets[symbols[s]]) for s in missing})
        if plan["resize_snapshot"] is None:
            book = book.model_copy(update={"holdings": tuple(
                h for h in book.holdings if h.security_id not in missing)})
    if plan["resize_snapshot"] is not None:
        marks = {}
        if target:
            securities = json.loads(plan["resize_snapshot"], parse_float=Decimal)["market"]["securities"]
            marks = {sid: Decimal(securities[sid]["raw_close"]) for sid in {h.security_id for h in book.holdings}}
        quotes = {sid: account.quotes[t] for sid, t in symbols.items() if t in account.quotes}
        orders = v3_allocation.transition(book, Decimal(plan["shadow_nav"]), target, marks, cash=account.cash,
                                          balances=balances, quotes=quotes, cap_entries=True, reviewed_outside=reviewed)
    elif target:
        budget = v3_history.slot_budget(account.prior_equity)
        orders = v3_batch.ordinary(book, balances, target, budget, {}, [])
    else:
        orders = []
    return _legs(orders, symbols, account)


def _legs(orders, symbols, account):
    legs = []
    for order in orders:
        sid = order["security_id"]
        ticker = symbols[sid]
        start = account.balances.get(ticker, Decimal(0))
        leg = dict(symbol=ticker, asset_id=str(account.assets[ticker]), starting_shares=decimal_text(start))
        if "shares" in order:
            leg.update(shares=order["shares"], retain=order.get("retain", "0"))
        else:
            leg.update(notional=order["notional"])
        legs.append(leg)
    return legs


def _identities(db, day, capture, plan, *, require_panel, instruments=None, extra=None, baseline=None, prices=None,
                migration=None):
    if "formation" in plan and not require_panel:
        return {}
    from . import rc1_collect

    row = rc1_collect.latest(db)
    if not row or row[0] != day or row[3] != capture:
        raise _invalid()
    catalog, state = rc1_collect.restore(db, row)
    if catalog is None and "formation" not in plan:
        raise _invalid()
    result = {}
    symbols = plan["action_tickers"].copy()
    if prices is not None:
        prices[BILL] = state.bill
    # An obsolete holding is supplied by broker UUID. Resolve its permanent key
    # in the same verified panel used for the current strategy.
    for key, name in (extra or {}).items():
        series = state.series.get(key)
        if series is None:
            if migration is None or catalog is not None or baseline is not None:
                raise _invalid()
            mark = state.exit_marks.get(key)
            if (not mark or not require_panel or prices is None or instruments is None
                    or row[2] != rc1_collect.FORMATION + migration.formation_sha256
                    or plan.get("formation", {}).get("capture") != capture.hex()
                    or name not in migration.positions or migration.positions[name].asset_id != key
                    or mark.asset.ticker != name or str(key) in symbols or name in symbols.values()):
                raise _invalid()
            symbols[str(key)] = name
            result[str(key)] = str(key)
            prices[name] = mark.bar.raw_close
            instruments[name] = mark.asset, mark.decision, day
            continue
        if str(series.permanent_id or key) in symbols:
            raise _invalid()
        symbols[str(series.permanent_id or key)] = name
    for key, series in state.series.items():
        sid = str(series.permanent_id or key)
        if sid not in symbols:
            continue
        item = catalog.entries.get(key) if catalog is not None else None
        if (sid in result or catalog is not None and (
                not item or item.decision.status != "eligible" or item.asset != series.asset)
                or key != series.asset.asset_id or series.valid_through != day or series.asset.ticker != symbols[sid]
                or str(key) != sid and (catalog is None or UUID(sid) in catalog.entries)):
            raise _invalid()
        if str(key) != sid and baseline is not None and (not item.since or item.since >= baseline):
            raise _invalid()
        result[sid] = str(key)
        if prices is not None:
            bar = series.bars[-1] if series.bars else None
            if (series.valid_from > day or not bar or bar.session != day
                    or not bar.volume or not isfinite(bar.volume) or bar.volume <= 0
                    or not bar.raw_close or not bar.raw_close.is_finite() or bar.raw_close <= 0):
                raise _invalid()
            prices[symbols[sid]] = bar.raw_close
        if instruments is not None:
            decision = item.decision if item else state.formation_types.get(key)
            since = max(series.valid_from, item.since or day) if item else day
            instruments[symbols[sid]] = series.asset, decision, since
    if result.keys() != symbols.keys():
        raise _invalid()
    return result


def propose(db, day: date, account: Account):
    return _propose(db, day, account, require_panel=False)[0]


def _propose(db, day: date, account: Account, *, require_panel: bool):
    row = db.execute("""
        SELECT request_id, plan_digest, capture FROM stocker_rebuild.rc1_publication WHERE session=%s
    """, (day,)).fetchone()
    if not row:
        raise _invalid()
    plan = v3_cycle.approved(db, account.session, *row[:2])
    if plan["close_session"] != str(day) or not plan.get("measurement_state"):
        raise _invalid()
    instruments, missing = {}, {}
    if account.reduce_only and (not require_panel or account.recover_from):
        raise _invalid()
    options = {"instruments": instruments} if require_panel else {}
    if account.recover_from or account.migration:
        if not require_panel or (account.migration and (account.recover_from or account.reduce_only)):
            raise _invalid()
        options["extra"] = {account.assets[t]: t for t in account.balances
                            if t != BILL and t not in plan["action_tickers"].values()}
        if account.migration:
            options["migration"] = account.migration
    if account.recover_from or account.reduce_only:
        options["baseline"] = account.recover_from or day
    ordinary = require_panel and not (account.recover_from or account.reduce_only)
    if account.fractional_history is not None and not ordinary:
        raise _invalid()
    priced = ordinary and needs_prices(plan, account.fractional_history)
    if account.price_session is not None:
        if not priced or account.price_session != day:
            raise _invalid()
        options["prices"] = {}
    identities = _identities(db, day, row[2], plan, require_panel=require_panel, **options)
    evidence = {}
    if priced:
        if account.price_session is None:
            raise _invalid()
        prices = options["prices"]
        if prices.keys() != account.assets.keys() or account.quotes and account.quotes != prices:
            raise _invalid()
        account = account.model_copy(update={"quotes": prices})
        evidence["valuation"] = dict(source="prior-close-v1", session=str(day), capture=row[2].hex())
    if account.recover_from:
        from . import rc1_catchup
        orders, symbols, missing, evidence = rc1_catchup.propose(db, day, plan, account, identities)
        legs = evidence.pop("legs") if "legs" in evidence else _legs(orders, symbols, account)
    elif account.reduce_only:
        from . import rc1_catchup, rc1_reductions
        evidence["basis"] = rc1_catchup.prior_for_sales(db, day, plan, account)
        legs, evidence["deferred_buys"] = rc1_reductions.sales(plan, account, identities)
    elif priced:
        evidence.update(_fractional(plan, account, identities, missing))
        legs = evidence.pop("legs")
    else:
        legs = _size(plan, account, identities=identities, carry=missing if require_panel else None)
        if ordinary:
            from . import rc1_fractional_continuation
            evidence.update(ownership=rc1_fractional_continuation.ownership(plan, account.assets), entry_slots={})
    proposal = dict(request_id=row[0], plan_digest=row[1], session=str(account.session),
                    exposure=plan["target_core_exposure"], account=account.model_dump(mode="json"), legs=legs, **evidence)
    if require_panel:
        continuing = {plan["action_tickers"][h["security_id"]] for h in plan["shadow_book"]["holdings"]
                      if not h.get("exit_reason") and Decimal(plan["target_core_exposure"])}
        rc1_admission.admit(proposal, instruments, missing, continuing)
        legs = proposal["legs"]
    if "ownership" in proposal:
        admitted = {leg["symbol"] for leg in legs if "notional" in leg}
        proposal["entry_slots"] = {s: slot for s, slot in proposal["entry_slots"].items() if s in admitted}
        if not admitted:
            proposal.pop("funding", None)
        omitted = proposal.get("issuer_admission", {}).get("omitted", {})
        if "fractional_residuals" in proposal:
            for name in omitted:
                proposal["fractional_residuals"].pop(name, None)
            if not proposal["fractional_residuals"]:
                del proposal["fractional_residuals"]
    elif any("shares" in leg for leg in legs) and any("notional" in leg for leg in legs):
        proposal["funding"] = rc1_funding.POLICY
    if account.migration:
        account.migration.confirm_exits(plan, proposal)
    return proposal, row[2]
