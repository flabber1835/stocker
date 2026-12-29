"""Compare a PAPER rehearsal's approved results with actual account activity."""

from dataclasses import replace
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
from math import ceil
import re
from uuid import UUID

from pydantic import TypeAdapter

from . import execution, paper_coordination, postgres, rc1_funding, rc1_posted, rc1_preview, v3_broker, v3_statement
from .alpaca_paper import PaperReadBlocked, check_equity
from .purchase_cost import buy_cost_matches, realized_buy_cost
from .paper_orders import (
    BROKER_EVIDENCE, UNSENT_REASONS, FillDecimal, TERMINAL_WITHOUT_FULL_FILL, fill_matches_session, fill_status_matches,
)
from .paper_sell import exit_order_id, planned_order_key, sale_fill_matches
from .planning import decimal_text
from .rc1_targets import Account

_FILL = TypeAdapter(FillDecimal)


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_FILL_DISCREPANCY")


def distinct_orders(receipts):
    """A pending intent without an acknowledgement has no broker ID yet."""
    ids = [UUID(row["broker_order_id"]) for row in receipts if "broker_order_id" in row]
    return len(set(ids)) == len(ids)


def _activity(snapshot, seen):
    ids, cash, trades = set(), [], {}
    for item in snapshot.activity:
        row = json.loads(item.content)
        _require(item.identifier not in ids and item.identifier not in seen and row["id"] == item.identifier
                 and sha256(item.content).hexdigest() == item.fingerprint)
        ids.add(item.identifier)
        if row["activity_type"] != "FILL":
            cash.append(item)
            continue
        check_equity(row, snapshot.account)
        _require(fill_matches_session(row["transaction_time"], str(snapshot.session)))
        trades.setdefault(row["order_id"], []).append(row)
    return ids, cash, trades


def apply_receipt(leg, receipt, holdings):
    """Apply the actual execution, including zero or partial terminal outcomes under review."""
    symbol = leg["symbol"]
    sell = "shares" in leg
    opening = holdings.get(symbol, Decimal(0))
    _require(opening == Decimal(leg["starting_shares"]) and receipt["asset_id"] == leg["asset_id"])
    # _receipts checks command status before matching individual fill details.
    complete = receipt.get("status", "reconciled") == "reconciled"
    units = Decimal(receipt.get("filled_shares", "0"))
    price = Decimal(receipt.get("fill_price", "0"))
    _require(units.is_finite() and price.is_finite())
    if units:
        _require(units > 0 and price > 0)
    else:
        _require(not {"fill_price", "filled_shares"} & receipt.keys())
    broker = "filled" if complete else receipt["broker_status"]
    _require(fill_status_matches(broker, has_fill=bool(units)))
    if not complete:
        _require(broker in TERMINAL_WITHOUT_FULL_FILL
                 and receipt["status"] == ("partial" if units else "blocked")
                 and receipt["reason"] == f"PAPER_ORDER_{broker.upper()}" and "filled_at" not in receipt)
    if sell:
        requested = Decimal(leg["shares"])
        _require(requested == Decimal(receipt["shares"]) and "notional" not in receipt
                 and opening - requested == Decimal(leg["retain"]) >= 0
                 and receipt.get("retained_shares", "0") == leg["retain"]
                 and opening - units == Decimal(receipt["remaining_shares"])
                 and sale_fill_matches(requested, units, broker))
        if opening == units:
            del holdings[symbol]
        else:
            holdings[symbol] = opening - units
    else:
        notional = Decimal(leg["notional"])
        cash = Decimal(receipt["cash_before"])
        _require(cash.is_finite() and cash >= notional and decimal_text(cash) == receipt["cash_before"]
                 and Decimal(receipt["notional"]) == notional and "shares" not in receipt
                 and receipt["starting_shares"] == leg["starting_shares"])
        _require(buy_cost_matches(notional, realized_buy_cost(units, price), broker,
                                  funded="approved_notional" in leg, fractional="group_limit" in leg))
        if units:
            holdings[symbol] = opening + units
    return round(units * price, 2) * (1 if sell else -1)


def _mean_matches(units, cost, average, fills):
    """Only a repeating rational mean can require rounding a broker average."""
    gross = units * Fraction(average)
    if gross == cost:
        return True
    places = -average.normalize().as_tuple().exponent
    if fills < 2 or not 6 <= places <= 18 or round(gross, 2) != round(cost, 2):
        return False
    mean = cost / units
    denominator = mean.denominator
    for prime in (2, 5):
        while denominator % prime == 0:
            denominator //= prime
    return denominator != 1 and round(mean, places) == average


def _formation_average(units, cost, average, wire):
    """A six-place Alpaca PAPER average may truncate. Both cent checks must agree."""
    _require(isinstance(wire, str) and re.fullmatch(r"[0-9]+\.[0-9]{6}", wire)
             and _FILL.validate_python(wire) == average)
    gross = units * Fraction(average)
    mean = cost / units
    return (round(gross, 2) == round(cost, 2) and ceil(100 * gross) == ceil(100 * cost)
            and (round(mean, 6) == average or 0 <= mean - Fraction(average) < Fraction(1, 10**6)))


def _upper_buy_average(leg, receipt, rows, units, cost, average):
    """A verified six-place Max average may overstate a multi-fill buy by less than one unit."""
    from .rc1_fractional_funding import HEADROOM_CENTS

    if (len(rows) < 2 or receipt["status"] != "reconciled" or "group_limit" not in leg
            or "approved_notional" not in leg or leg["approved_notional"] != receipt.get("approved_notional")):
        return False
    gross = units * Fraction(average)
    principal = Fraction(Decimal(leg["notional"]))
    budget = Fraction(Decimal(leg["approved_notional"]))
    debit = round(cost, 2)
    # The independently observed debit and the stored receipt must agree
    # exactly. Both group calculations must reserve the entire principal.
    if not (0 < gross - cost < units / 10**6 and any(Decimal(t["price"]) >= average for t in rows)
            and round(gross, 2) == debit and gross <= principal
            and buy_cost_matches(principal, debit, "filled", funded=True, fractional=True)
            and principal + Fraction(HEADROOM_CENTS, 100) <= min(budget, Fraction(Decimal(leg["group_limit"])))):
        return False
    native, reported = ceil(100 * cost), ceil(100 * gross)
    # A higher wire ceiling is conservative only here. An unclipped buy
    # leaves at most one cent on either basis, never a carryable obligation.
    return (native == reported or
            native == debit * 100 == reported - 1 and reported == principal * 100 == budget * 100 - HEADROOM_CENTS)


def _match(leg, receipt, rows, holdings, *, formation=False):
    symbol = leg["symbol"]
    sell = "shares" in leg
    if "max_completion" in receipt:
        _require(formation and not sell)
    if "filled_shares" not in receipt:
        _require(rows is None)
        return apply_receipt(leg, receipt, holdings)
    _require(rows)
    if formation:
        from . import aegis_evidence

        if receipt["status"] == "partial":
            _require(all(aegis_evidence.times(receipt["target_session"], t["transaction_time"],
                                              intent=receipt.get("intent_at"), record=receipt) for t in rows))
        else:
            _require(aegis_evidence.times(receipt["target_session"], receipt["filled_at"], rows,
                                          intent=receipt.get("intent_at"), record=receipt))
    units = cost = Fraction()
    for trade in rows:
        _require(trade.get("asset_id", leg["asset_id"]) == leg["asset_id"])
        _require("client_order_id" not in trade or trade["client_order_id"] == receipt["client_order_id"])
        _require(trade["symbol"] == symbol and trade["side"] == ("sell" if sell else "buy")
                 and isinstance(trade["qty"], str) and isinstance(trade["price"], str))
        quantity, price = _FILL.validate_python(trade["qty"]), _FILL.validate_python(trade["price"])
        _require(quantity.is_finite() and quantity > 0 and price.is_finite() and price > 0)
        units += Fraction(quantity)
        cost += Fraction(quantity) * Fraction(price)
    average = _FILL.validate_python(receipt["fill_price"])
    _require(units == Decimal(receipt["filled_shares"]) and average.is_finite() and average > 0)
    matches = _mean_matches(units, cost, average, len(rows))
    ceiling_matches = "group_limit" not in leg or ceil(100 * cost) == ceil(100 * units * Fraction(average))
    if formation and "average_wire" in receipt:
        # Only a verified Max order with independently identified native fills.
        # The caller also requires exact account cash, holdings and no extra activity.
        _require((sell or "group_limit" in leg) and (
            (receipt["status"] == "reconciled" and receipt["broker_status"] == "filled")
            or (receipt["status"] == "partial" and receipt["broker_status"] in ("canceled", "expired"))))
        supported = _formation_average(units, cost, average, receipt["average_wire"])
        matches = matches or (len(rows) > 1 and supported)
        if not sell and not (matches and ceiling_matches):
            _require(_upper_buy_average(leg, receipt, rows, units, cost, average))
            return apply_receipt(leg, receipt, holdings)
    _require(matches and ceiling_matches)
    return apply_receipt(leg, receipt, holdings)


def _session_intents(db, key, day):
    """Include conflicts that match only the plan or only the date."""
    return db.execute(f"""
        SELECT client_order_id, security_id, kind, result, plan_request_id, shares, notional FROM {execution.INTENTS}
        WHERE plan_request_id = %s OR result->>'target_session' = %s
    """, (key, str(day))).fetchall()


def _receipts(db, coordinator, selected, approval_id, observed, *, progress=False, unsent=None, terminal=None,
              require_quiet=False):
    day, account = observed.session, observed.account
    legs = rc1_preview.verified_legs(coordinator, account, day, selected, approval_id)
    _require(legs is not None)
    key = selected.saved["request_id"]
    _require(db.execute(f"SELECT account_id FROM {execution.PAPER_ACCOUNT}").fetchall() == [(account,)])
    intents = _session_intents(db, key, day)
    legs = rc1_funding.applied(db, selected, approval_id, legs, {row[1]: row[3] for row in intents})
    sequence = rc1_posted.sequence(selected, legs)
    if any("max_completion" in row[3] for row in intents):
        from . import aegis_evidence
        _require(aegis_evidence.valid_sequence(selected.saved["proposal"], sequence,
                                                {row[1]: row[3] for row in intents}))
    if terminal is not None:
        _require(progress and unsent is None and 0 < len(intents) <= len(sequence)
                 and terminal["security_id"] == sequence[len(intents) - 1]
                 and terminal["status"] in ("partial", "blocked") and terminal in [i[3] for i in intents])
    if unsent is not None:
        _require(progress and unsent.get("status") == "blocked"
                 and unsent.get("reason") in UNSENT_REASONS and not any(k in unsent for k in BROKER_EVIDENCE))
        _require(0 < len(intents) <= len(sequence))
        symbol = sequence[len(intents) - 1]
        leg = legs[symbol]
        side = "sell" if "shares" in leg else "buy"
        order_key = planned_order_key(account, day, f"{side}:{symbol}" if len(legs) > 1 else None)
        oid = exit_order_id(order_key)
        expected = ("paper_exit", Decimal(leg["shares"]), None) if side == "sell" else (
            "paper_entry", None, Decimal(leg["notional"]))
        kind, shares, notional = expected
        _require((oid, symbol, kind, unsent, key, shares, notional) in intents
                 and unsent["security_id"] == symbol and unsent["asset_id"] == leg["asset_id"]
                 and unsent["plan_request_id"] == key and unsent["plan_approval_id"] == approval_id
                 and unsent["target_session"] == str(day) and unsent["client_order_id"] == oid
                 and (unsent.get("shares"), unsent.get("notional")) == (leg.get("shares"), leg.get("notional"))
                 and unsent.get("retained_shares", "0") == leg.get("retain", "0")
                 and (side == "sell" or unsent["starting_shares"] == leg["starting_shares"]))
        intents = [i for i in intents if i[0] != oid]
    if progress:
        claim_count, = coordinator.execute(f"""
            SELECT count(*) FROM {paper_coordination.CLAIMS} WHERE approval_id=%s
        """, (approval_id,)).fetchone()
        _require(claim_count == len(intents))
        _require(not db.execute(f"""
            SELECT FROM {execution.PREFLIGHT} WHERE target_session=%s AND
                (plan_request_id IS DISTINCT FROM %s OR %s)
        """, (day, key, bool(legs) and not rc1_posted.active(selected))).fetchall())
    else:
        _require(len(sequence) == len(intents))
    saved = postgres.load_result(db, key)
    _require(saved == selected.saved)
    if not legs:
        quiet = db.execute(f"""
            SELECT result FROM {execution.PREFLIGHT} WHERE target_session=%s AND plan_request_id=%s
        """, (day, key)).fetchone()
        if quiet is not None or not progress or require_quiet:
            _require(quiet == (dict(status="no_trade", target_session=str(day), plan_request_id=key,
                                    plan_approval_id=approval_id, paper_account_id=str(account)),))
    _require(paper_coordination.has_claims(coordinator, tuple(i[0] for i in intents), approval_id))
    results = {}
    for oid, symbol, kind, receipt, stored_key, shares, notional in intents:
        _require(symbol in sequence and symbol not in results)
        side = "sell" if "shares" in legs[symbol] else "buy"
        order_key = planned_order_key(account, day, f"{side}:{symbol}" if len(legs) > 1 else None)
        _require(stored_key == key and kind == ("paper_exit" if side == "sell" else "paper_entry")
                 and (shares, notional) == ((Decimal(legs[symbol]["shares"]), None) if side == "sell"
                                           else (None, Decimal(legs[symbol]["notional"])))
                 and oid == exit_order_id(order_key) == receipt["client_order_id"]
                 and key == receipt["plan_request_id"] and approval_id == receipt["plan_approval_id"]
                 and receipt["security_id"] == symbol and receipt["target_session"] == str(day)
                 and (receipt == terminal or (receipt["status"] == "reconciled" and receipt["broker_status"] == "filled"
                     and fill_matches_session(receipt["filled_at"], str(day))))
                 and UUID(receipt["broker_order_id"]).int)
        if selected.saved["proposal"].get("aegis_paper") in ("formation/1", "continuation/1"):
            from . import aegis_evidence

            if receipt["status"] == "reconciled":
                _require(aegis_evidence.times(str(day), receipt["filled_at"], intent=receipt.get("intent_at"),
                                              record=receipt))
            _require(receipt.get("asset_id") == legs[symbol]["asset_id"]
                     and receipt.get("starting_shares") == legs[symbol]["starting_shares"])
        results[symbol] = receipt
    _require(distinct_orders(results.values()))
    return legs, results


def reconcile(db, coordinator, selected, approval_id, prior, observed, listings, links=()):
    """Return a proposed next statement. Require complete independent evidence."""
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            legs, receipts = _receipts(db, coordinator, selected, approval_id, observed)
            account = Account.model_validate(selected.saved["proposal"]["account"])
            _require(account.session == observed.session and account.account == observed.account)
            holdings = account.balances.copy()
            ids, cash, trades = _activity(observed, prior.seen)
            change = Decimal(0)
            for symbol in rc1_posted.sequence(selected, legs):
                leg = legs[symbol]
                receipt = receipts[symbol]
                _require(account.assets[symbol] == UUID(leg["asset_id"]))
                change += _match(leg, receipt, trades.pop(receipt["broker_order_id"], None), holdings,
                                 formation=selected.saved["proposal"].get("aegis_paper") in ("formation/1", "continuation/1"))
            _require(not trades and all(listings[s].asset_id == account.assets[s] and listings[s].ticker == s
                                        for s in holdings))
            nontrade = replace(observed, cash=observed.cash - change, activity=tuple(cash))
            next_state = v3_statement.reconcile(prior, nontrade, links, holdings, listings)
            _require(account.cash in (prior.cash, next_state.cash) and observed.cash >= 0)
            return next_state.model_copy(update={"cash": observed.cash, "seen": prior.seen.union(ids)})
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_FILL_DISCREPANCY") from None


def progress(db, selected, approval_id, observed, *, unsent=None, terminal=None, cash_links=(), reviewed_cash=(),
             sequence_out=None, require_quiet=False):
    """Verify an exact prefix of a supervised opening. No submission or settlement."""
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            _require(selected.saved["status"] == "rc1_supervised")
            v3_broker.require_long_positions(observed.positions)
            legs, receipts = _receipts(db, db, selected, approval_id, observed, progress=True,
                                       unsent=unsent, terminal=terminal, require_quiet=require_quiet)
            account = Account.model_validate(selected.saved["proposal"]["account"])
            _require(account.session == observed.session and account.account == observed.account)
            sequence = rc1_posted.sequence(selected, legs)
            completed = sequence[:len(receipts)]
            _require(set(completed) == receipts.keys())
            seen = frozenset(link.identifier for link in reviewed_cash)
            _require(len(seen) == len(reviewed_cash))
            ids, extra, trades = _activity(observed, seen)
            if account.max_delivery is not None:
                from . import aegis_delivery
                _require(not legs and not receipts and not reviewed_cash and not cash_links and not trades
                         and selected.saved["proposal"].get("aegis_paper") == "continuation/1")
                if account.cash_review:
                    from . import rc1_opening_cash
                    rc1_opening_cash.basis(db, account)
                aegis_delivery.confirm(account, extra)
                extra = []
            elif account.cash_review is not None:
                from . import rc1_opening_cash
                rc1_opening_cash.basis(db, account)
                _require(ids.isdisjoint(f.identifier for f in account.cash_review.fees
                                        if f.posted != account.session))
                identifiers = {link.identifier for link in account.cash_review.links}
                identifiers.update(fee.identifier for fee in account.cash_review.fees)
                postings = [item for item in extra if item.identifier in identifiers]
                reviewed_cash += rc1_opening_cash.confirm(account, postings)
                seen = seen.union(identifiers)
                extra = [item for item in extra if item.identifier not in identifiers]
            cash, holdings = account.cash, account.balances.copy()
            for symbol in completed:
                leg, receipt = legs[symbol], receipts[symbol]
                _require(account.assets[symbol] == UUID(leg["asset_id"]))
                cash += _match(leg, receipt, trades.pop(receipt["broker_order_id"], None), holdings,
                               formation=selected.saved["proposal"].get("aegis_paper") in ("formation/1", "continuation/1"))
                _require(cash >= 0)
            _require(not trades)
            expected = {s: (account.assets[s], q) for s, q in holdings.items()}
            actual = {p.symbol: (p.asset_id, p.shares) for p in observed.positions}
            _require(len(actual) == len(observed.positions) and actual == expected)
            if cash_links:
                # Positions are already proven above. Check only the non-trade
                # statement, without using any credits to fund the fill prefix.
                claims = {link.claim.action: link.claim for link in reviewed_cash}
                prior = v3_statement.Statement(account=account.account, session=selected.saved["reviewed_close"],
                                               cash=str(cash), outstanding=reviewed_cash,
                                               seen=seen, claims=tuple(claims.values()))
                nontrade = replace(observed, activity=tuple(extra), positions=())
                v3_statement.reconcile(prior, nontrade, cash_links, {}, {})
            else:
                _require(not extra and observed.cash == cash)
            if sequence_out is not None:
                sequence_out.extend(sequence)
            return len(completed) - int(terminal is not None)
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_FILL_DISCREPANCY") from None


def complete(db, selected, key, observed):
    """A zero-funded decision still requires the original immutable preflight."""
    sequence = []
    count = progress(db, selected, key, observed, sequence_out=sequence, require_quiet=True)
    if count != len(sequence):
        raise PaperReadBlocked("RC1_OPENING_INCOMPLETE")
    return count
