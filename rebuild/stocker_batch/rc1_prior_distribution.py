"""Recover only a late stock dividend that removed one unused prior price."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

from . import rc1_actions, rc1_collect, rc1_daily, rc1_history, rc1_prior_decision
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, session_input
from .rc1_evidence import valid_cusip


def _conflict():
    return PlanningRefused("RC1_PRIOR_ACTION_CONFLICT", "Review the original distribution and ranking")


def _positive(value):
    return (type(value) in (Decimal, int) and Decimal(value).is_finite()
            and Decimal(value).as_tuple().exponent >= -32 and 0 < value < 1_000_000)


def _terms(event, before, current, prior):
    symbol, code = event["symbol"], event["cusip"]
    identifier = parse_nonzero_uuid(event["id"])
    if (not identifier or not valid_cusip(code) or event.keys() != {
            "id", "symbol", "cusip", "additional_rate", "rate", "record_date", "payable_date",
            "process_date", "ex_date"} or session_input(event["ex_date"]) != prior
            or not session_input(event["record_date"]) <= session_input(event["payable_date"]) <= prior
            or not before.start <= session_input(event["process_date"]) <= before.end
            or not _positive(event["additional_rate"]) or not _positive(event["rate"])
            or Fraction(event["rate"]) != 1 + Fraction(event["additional_rate"])):
        raise _conflict()

    def companion(batch, *, revised):
        rc1_actions.check_families(batch.groups)
        cash = None
        for kind, rows in batch.groups.items():
            for row in rows:
                if revised and kind == "stock_dividends" and row is event:
                    continue
                if parse_nonzero_uuid(row["id"]) == identifier:
                    raise _conflict()
                if not rc1_actions.overlaps(kind, row, {symbol}, {code}):
                    continue
                if (kind != "cash_dividends" or cash or not parse_nonzero_uuid(row["id"])
                        or row.get("symbol") != symbol or row.get("cusip") != code
                        or row.get("ex_date") != str(prior) or not _positive(row.get("rate"))
                        or any(k.endswith(("_symbol", "_cusip")) for k in row)
                        or row["record_date"] != event["record_date"] and not (revised and row["record_date"] == str(prior))
                        or session_input(row["payable_date"]) < prior):
                    raise _conflict()
                cash = rc1_actions.fingerprint(kind, {k: v for k, v in row.items() if k != "record_date"})
        if cash is None:
            raise _conflict()
        return cash

    if companion(before, revised=False) != companion(current, revised=True):
        raise _conflict()


def _listing(catalog, symbol):
    match, = (entry for entry in catalog.entries.values() if entry.asset.ticker == symbol)
    if match.decision.status != "eligible" or catalog.entries[match.asset.asset_id] != match:
        raise _conflict()
    return match.asset


def _resolve(db, root, row, previous, catalog, captured, account, plan):
    prior, day = row[0], catalog.session
    pin = rc1_daily.publication_pins(db)[prior]
    if row[1] or not pin or previous.catalog.session != prior:
        raise _conflict()
    before = rc1_daily.verify_day(db, root, prior, expected=pin)[1]
    current = rc1_daily.verify_day(db, root, day, expected=rc1_collect.input_digest(*captured))[1]
    retained = {s.asset.ticker for s in previous.series.values() if s.bars[-1]}
    event, = (r for r in current.groups.get("stock_dividends", ())
              if r["ex_date"] == str(prior) and r["symbol"] in retained)
    _terms(event, before, current, prior)
    asset = _listing(catalog, event["symbol"])
    key = asset.asset_id
    old = previous.series[key]
    if (asset != _listing(previous.catalog, asset.ticker) or asset != old.asset
            or old.permanent_id or old.signal_scale != 1 or old.acquisitions or old.applied_splits
            or old.valid_through != prior or old.bars[-1].session != prior):
        raise _conflict()
    actions = rc1_history.action_index(current.groups)
    boundary, = actions[asset.ticker]
    if boundary.identity != rc1_actions.fingerprint("stock_dividends", event):
        raise _conflict()
    screened = rc1_history.screen(old, actions, prior)
    rc1_prior_decision.require_unchanged(db, row, account, plan, key, screened, event["cusip"])
    return replace(previous, series=previous.series | {key: screened})


def rescreen(db, root, row, previous, catalog, captured, account, plan):
    try:
        return _resolve(db, root, row, previous, catalog, captured, account, plan)
    except PlanningRefused:
        raise
    except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        raise _conflict() from error
