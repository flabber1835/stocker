"""Prove continuity from a verified PAPER opening to the latest strategy publication."""

from decimal import Decimal
import json

from . import disputes, postgres, rc1_account_basis, rc1_residual, rc1_waiting, v3_cycle
from .paper_orders import valid_paper_symbol
from .planning import closing_calendar
from .v3_allocation import BILL


def _require(condition):
    if not condition:
        raise rc1_residual.invalid()


def _publications(db, day, account, basis):
    start = account.recover_from
    cal = closing_calendar(day)
    _require(start <= day and cal.is_session(start) and cal.next_session(day).date() == account.session)
    first = cal.previous_session(start).date()
    dates = tuple(cal.sessions_in_range(first, day).date)
    if account.reduce_only:
        _require(len(dates) == 2 and not (basis["interrupted"] or basis["reduced"] or basis["omitted"]))
    else:
        _require(len(dates) > 2 or basis["interrupted"] or basis["reduced"])
    rows = db.execute(f"""
        SELECT p.session, p.request_id, p.plan_digest, p.account, c.frozen_input->>'snapshot'
        FROM stocker_rebuild.rc1_publication p JOIN {postgres.TABLE} c USING (request_id)
        WHERE p.session BETWEEN %s AND %s ORDER BY p.session
    """, (first, day)).fetchall()
    _require(tuple(row[0] for row in rows) == dates and not disputes.held(db, account.session))
    parent = digest_parent = prior = None
    delayed = False
    for close, key, digest, shadow, frozen in rows:
        candidate = v3_cycle.approved(db, cal.next_session(close).date(), key, digest)
        _require(candidate["source"] == "historical" and candidate["close_session"] == str(close)
                 and candidate.get("measurement_state")
                 and (not candidate.get("deferred") or parent is not None and close < day)
                 and candidate["action_account"] == str(shadow) == str(rows[0][3]) != str(account.account))
        snapshot = json.loads(frozen, parse_float=Decimal)
        market = snapshot["market"]
        if parent is None:
            _require((key, digest, candidate["target_core_exposure"]) ==
                     (basis["request_id"], basis["plan_digest"], basis["exposure"]))
        else:
            _require(candidate.get("action_parent") == snapshot.get("prior_request_id") == parent
                     and snapshot.get("prior_digest") == digest_parent
                     and candidate["prior_exposure"] == Decimal(prior["target_core_exposure"])
                     and "formation" not in candidate
                     and all(e["kind"] in {"dividend", "pending_dividend", "dividend_release"}
                             for e in market.get("events", ())))
            if prior.get("deferred") or candidate.get("deferred"):
                rc1_waiting.transition(db, close, parent, digest_parent, prior, candidate)
                delayed = True
        if delayed and close == day:
            rc1_waiting.verify(db, shadow, day, key)
        parent, digest_parent, prior = key, digest, candidate
        yield candidate, market


def _episodes(sequence, plan, exits, pending=()):
    """A sold and later repurchased name is not the same holding."""
    seen, previous, tickers = set(), {}, {}
    anchor = None
    stable = True
    for index, (candidate, market) in enumerate(sequence):
        if anchor is None:
            anchor = candidate
            seen.update(exits.keys() - anchor["action_tickers"].keys())
        stable &= candidate["target_core_exposure"] == anchor["target_core_exposure"]
        book = candidate["shadow_book"]
        current = {}
        for lot in (*book["holdings"], *book["entries"]):
            sid = lot["security_id"]
            name = candidate["action_tickers"][sid]
            identity = lot["slot"], lot["issuer_id"]
            if name in pending:
                # Dated publications are consecutive. Entries become age zero at the next close.
                identity += (index + 1 if "intended" in lot else index - lot.get("age", 0),)
            _require(sid not in current and tickers.setdefault(sid, name) == name
                     and (sid not in seen or previous.get(sid) == identity))
            if not lot.get("exit_reason"):
                current[sid] = identity
            seen.add(sid)
        previous = current
    _require(anchor and candidate == plan)
    return anchor, current, market, stable


def prior_for_sales(db, day, plan, account):
    prior = account.model_copy(update={"recover_from": day})
    basis = rc1_account_basis.read(prior)
    _, _, latest, _ = _episodes(_publications(db, day, prior, basis), plan, basis["exits"])
    _require(not latest.get("events") and not basis.get("fractional_history"))
    return basis


def propose(db, day, plan, account, identities):
    basis = rc1_account_basis.read(account)
    exits = {sid: basis["exits"][asset] for sid, asset in identities.items() if asset in basis["exits"]}
    _require(len(exits) == len(basis["exits"]))
    history = basis.get("fractional_history")
    completed = set(basis.get("fractional_completed", ()))
    tracked = completed.union(history["remaining"] if history else ())
    anchor, continuing, latest, stable = _episodes(
        _publications(db, day, account, basis), plan, exits, tracked)
    resizing = basis["resizing"]
    if resizing is None:
        resizing = anchor["resize_snapshot"] is not None
    first = anchor["action_tickers"]
    tickers = plan["action_tickers"]
    # The anchor normally proves the permanent key. An interrupted exit
    # already absent there needs the earlier approval's explicit mapping.
    for sid, name in exits.items():
        asset = identities[sid]
        _require(name in account.balances and (first[sid] == name if sid in first else
                 basis.get("obsolete_security_ids", {}).get(asset, asset) == sid))
    old = {sid: name for sid, name in first.items() if name in account.balances} | exits
    symbols = old | tickers | {BILL: BILL}
    _require(latest and account.account.int
             and BILL not in first and BILL not in tickers
             and len(symbols) == len(set(symbols.values())) == len(set(account.assets.values()))
             and set(symbols.values()) == account.assets.keys() == account.quotes.keys()
             and account.balances.keys() <= set(old.values()) | {BILL}
             and all(valid_paper_symbol(t) and account.assets[t].int for t in account.assets)
             and all(identities.get(sid) == str(account.assets[t])
                     for sid, t in symbols.items() if sid != BILL))
    ids = {t: sid for sid, t in symbols.items()}
    balances = {ids[t]: q for t, q in account.balances.items()}
    quotes = {ids[t]: q for t, q in account.quotes.items()}
    target = Decimal(plan["target_core_exposure"])
    changed = target != Decimal(basis["exposure"])
    unfinished = {ids[t]: Decimal(q) for t, q in basis["unfinished"].items()
                  if t in ids and (t == BILL or first.get(ids[t]) == t)}
    implemented = basis["exposure"]
    if basis["interrupted"] or basis["reduced"]:
        implemented = None
        if basis["no_fills"]:
            if basis["resizing"] is not None:
                implemented = basis["inherited"]
            elif "formation" not in anchor:
                implemented = str(anchor["prior_exposure"])
    reversed_unfilled = changed and implemented is not None and target == Decimal(implemented)
    if reversed_unfilled:
        unfinished = {}
    resize = (changed and not reversed_unfilled
              or not changed and resizing and (basis["interrupted"] or basis["reduced"]))
    missing = {t: asset for t, asset in basis["omitted"].items()
               if not changed and ids.get(t) in continuing and first.get(ids[t]) == t}
    _require(all(identities[ids[t]] == asset for t, asset in missing.items()))
    marks = {sid: Decimal(latest["securities"][sid]["raw_close"]) for sid in continuing
             if target and sid in latest["securities"] and latest["securities"][sid].get("raw_close") is not None}
    omitted = {ids[t] for t in missing}
    evidence = dict(basis=basis, implemented_exposure=implemented)
    obsolete = {identities[sid]: sid for sid in old.keys() - tickers.keys() if identities[sid] != sid}
    if obsolete:
        evidence["obsolete_security_ids"] = obsolete
    if basis.get("fractional"):
        from . import rc1_fractional_continuation, rc1_fractional_history, rc1_fractional_targets

        if not stable:
            history = None
        try:
            ownership = rc1_fractional_continuation.ownership(plan, account.assets)
            carry = rc1_fractional_history.carried(history, ownership, target)
            if history:
                expected = {history["ownership"][t]["security_id"] for t in history["remaining"]}
                _require(carry.keys() == expected & (continuing.keys() | {BILL}))
            spent = completed & ownership.keys() if stable and resize else set()
            allocation = rc1_residual.fractional(plan, account, marks, balances, quotes, resize=resize,
                                                 omitted=omitted, carry=carry, spent={ids[t] for t in spent})
            evidence.update(rc1_fractional_targets._proposal(
                account, target, symbols, ownership, balances, allocation, omitted))
            if resize:
                spent.update(symbols[sid] for sid in carry.keys() & balances.keys() - allocation.budgets.keys())
                spent.difference_update(evidence.get("fractional_residuals", {}))
                if spent:
                    evidence["recovery_completed"] = sorted(spent)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError):
            raise rc1_residual.invalid() from None
        orders = []
    else:
        resize |= target < 1 and (BILL not in balances or BILL in unfinished)
        orders = rc1_residual.remaining(plan, account, marks, balances, quotes, resize=resize,
                                        omitted=omitted, unfinished=unfinished)
    evidence["recovery_resize"] = resize
    return orders, symbols, missing, evidence
