"""Reviewed retrospective eligibility. No payments or pricing overrides."""

from dataclasses import dataclass, replace
from fractions import Fraction

from stocker_batch import figi, rc1_cold_start as cold, rc1_formation_inputs as inputs
from stocker_batch import rc1_formation_dividends as dividends
from stocker_batch.planning import PlanningRefused, session_input
from tools import adr_notices


@dataclass(frozen=True)
class Evidence:
    cusip: str
    history: adr_notices.History


def _invalid():
    return PlanningRefused("DIVIDEND_CLASS_UNPROVEN", "Verify frozen listing classifications")


def classified(root, panel, seal):
    """The paired reader omits the classifications retained in the original capture."""
    if cold._receipt(root) != seal:
        raise _invalid()
    universe = inputs.directory(root, panel.days[-1], None, resume=True)
    found = {}
    for _, group in inputs._classified_batches(root, universe):
        for asset, decision in group.values():
            stock = panel.stocks.get(str(asset.asset_id))
            if stock is None:
                continue
            if asset != stock.asset or asset.asset_id in found:
                raise _invalid()
            found[asset.asset_id] = decision
    if len(found) != len(panel.stocks) or panel.classifications and panel.classifications != found:
        raise _invalid()
    return replace(panel, classifications=found)


def _terms(panel, session, key, records, evidence):
    stock = panel.stocks[key]
    observed = set()
    for record in records:
        # Also bound precision and validate the declaration date for a single ADR.
        dividends._component(record, stock.asset.ticker, session, key, grouped=True)
        row = record[1]
        if row["foreign"] is not True or row.get("record_date") != str(session):
            raise dividends.invalid()
        observed.add((session_input(row["payable_date"]), Fraction(row["rate"])))
    code, = {row["cusip"] for _, row, _ in records}
    if code != evidence.cusip:
        raise dividends.invalid()
    payments = adr_notices.payments(evidence.history, code, session)
    if any(p.status != "Final" or p.announced >= session for p in payments):
        raise PlanningRefused("ADR_TERMS_NOT_FINAL", "Require a final announcement before the opening date")
    expected = {(p.payable, p.gross) for p in payments}
    net_only = {(p.payable, p.net) for p in payments if p.net != p.gross}
    if (len(expected) != len(payments) or len(observed) != len(records)
            or observed != expected or observed & net_only):
        raise PlanningRefused("ADR_GROSS_MISMATCH", "Verify one dated gross payment per source")


def require(panel, session, key, histories):
    """Additional conditions only. The caller must still run the original formation checks."""
    records = panel.events.get((session, key), ())
    history = histories.get(key) if histories is not None else None
    if not any(kind == "cash_dividends" for kind, _, _ in records):
        if history is not None:
            try:
                rows, cutoff = adr_notices._read(history.history, history.cusip)
                missing = any(adr_notices._date(row["recordDate"]) == session for row in rows)
            except (AttributeError, TypeError, KeyError, ArithmeticError, ValueError, RecursionError):
                raise dividends.invalid() from None
            if missing or session > cutoff:
                raise PlanningRefused("ADR_COVERAGE_UNPROVEN", "Reconcile missing payment groups")
        return
    asset = panel.stocks[key].asset
    decision = panel.classifications.get(asset.asset_id)
    if (str(asset.asset_id) != key or not decision or decision.status != "eligible"
            or decision.kind not in figi.TYPES or decision.broad != figi.TYPES[decision.kind]):
        raise _invalid()
    if decision.broad != "Depositary Receipt":
        if history is not None:
            raise _invalid()
        return
    if decision.kind != "ADR" or history is None:
        raise PlanningRefused("ADR_HISTORY_REQUIRED", "Obtain independent depositary payment evidence")
    try:
        _terms(panel, session, key, records, history)
    except PlanningRefused:
        raise
    except (TypeError, KeyError, ValueError, AttributeError):
        raise dividends.invalid() from None
