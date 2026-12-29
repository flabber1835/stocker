"""Insert and reproduce the fractional purchase group under the PAPER lock."""

from decimal import Decimal, localcontext
from hashlib import sha256

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from . import execution, postgres, rc1_fractional_funding, rc1_funding
from .alpaca_paper import PaperReadBlocked
from .planning import decimal_text
from .v3_allocation import BILL

POLICY = "fractional-posted-v2"


def _require(ok):
    if not ok:
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY")


def active(selected):
    return selected.saved["proposal"].get("funding") == POLICY


def verify_debit(db, client, receipt):
    """A one-cent exception commits only with the entire observed prefix."""
    from datetime import date
    from . import rc1_approval, rc1_supervised, rc1_targets

    day = date.fromisoformat(receipt["target_session"])
    key = receipt["plan_approval_id"]
    selected = rc1_approval.load(db, client.account_id, day, key)
    _require(active(selected) and selected.saved["request_id"] == receipt["plan_request_id"])
    account = rc1_targets.Account.model_validate(selected.saved["proposal"]["account"])
    rc1_supervised._progress(db, client, account, selected, key)


def rounding_buffer(buys, limit):
    """At most half a cent of positive gross rounding per earlier funded leg."""
    # Gross budgets are in the verified purchase order. Count only orders
    # reachable in a first pass before the reserve, even for a clipped group.
    possible = 0
    for budget in buys.values():
        if limit < 2:
            break
        if budget >= 2:
            possible += 1
            limit -= min(limit, budget)
    return Decimal(possible // 2).scaleb(-2)


def _decisions(proposal, buys, cash, power):
    owners = proposal["ownership"]
    slots = proposal["entry_slots"]
    _require(buys and slots.keys() <= buys.keys() and BILL not in slots)
    names = {}
    for name in buys:
        owner = owners[name]
        sid = owner["security_id"]
        _require(owner["asset_id"] == proposal["account"]["assets"][name]
                 and (sid == BILL) == (name == BILL) and sid != "SENTINEL:BIL")
        names["SENTINEL:BIL" if name == BILL else sid] = name
    _require(len(names) == len(buys))
    reserve = Decimal(0)
    if "aegis_rounding" in proposal:
        _require(proposal["aegis_rounding"] == "gross/1" and proposal.get("aegis_series")
                 and proposal.get("aegis_paper") in ("formation/1", "continuation/1"))
        reserve = max(cash - power, 0) + rounding_buffer(buys, min(cash, power))
    purchases = rc1_fractional_funding.allocate(
        {sid: buys[name] for sid, name in names.items()},
        {sid: slots[name] for sid, name in names.items() if name in slots},
        account_cash=cash, buying_power=power, pending_credit=Decimal(0), reserved_debit=reserve)
    rows = [dict(symbol=names[p.security_id], status=p.status, approved_notional=decimal_text(p.budget),
                 notional=decimal_text(p.notional or Decimal(0))) for p in purchases]
    _require([r["symbol"] for r in rows] == list(buys))
    return rows


def validate(proposal, buys):
    """Check priority and cent amounts even before the proceeds are known."""
    try:
        if "testudo_band" in proposal:
            from . import testudo_posted
            testudo_posted.validate(proposal)
        _decisions(proposal, buys, Decimal(0), Decimal(0))
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY") from None


def _proof(selected, approval, receipts, cash, power):
    plan, proposal = selected.plan, selected.saved["proposal"]
    _require(active(selected))
    sales = {name: receipts[name] for name in plan.exits}
    if "testudo_band" in proposal:
        from . import testudo_posted
        group = testudo_posted.price(proposal, plan.buys, cash, power)
    else:
        group = dict(purchases=_decisions(proposal, plan.buys, cash, power))
    body = dict(status="funding", policy=POLICY, plan_request_id=selected.saved["request_id"],
                plan_approval_id=approval, paper_account_id=proposal["account"]["account"],
                target_session=str(plan.target_session), cash=decimal_text(cash),
                buying_power=decimal_text(power), sales=sha256(postgres.canonical_json(sales)).hexdigest(),
                **group)
    return dict(body, digest=sha256(postgres.canonical_json(body)).hexdigest())


def _prior(db, selected):
    rows = db.execute(f"""
        SELECT target_session, plan_request_id, result FROM {execution.PREFLIGHT}
        WHERE target_session=%s OR plan_request_id=%s
    """, (selected.plan.target_session, selected.saved["request_id"])).fetchall()
    if not rows:
        return None
    _require(len(rows) == 1 and rows[0][:2] == (selected.plan.target_session, selected.saved["request_id"])
             and isinstance(rows[0][2], dict))
    return rows[0][2]


def _terms(legs, proof, receipts, lookup_symbol):
    """Preserve the original leg set for order IDs. A zero is a deferred buy."""
    from .purchase_cost import buy_cost_matches

    result = legs.copy()
    with localcontext() as ctx:
        ctx.prec = 64
        cash = Decimal(proof["cash"])
        limit = min(cash, Decimal(proof["buying_power"]))
        if "band_limit" in proof:
            limit = min(limit, Decimal(proof["band_limit"]))
        for row in proof["purchases"]:
            name, amount = row["symbol"], Decimal(row["notional"])
            terms = dict(approved_notional=row["approved_notional"], notional=row["notional"],
                         cash_before=decimal_text(cash))
            _require(legs[name]["notional"] == terms["approved_notional"])
            if name in receipts:
                _require(amount > 0 and all(receipts[name].get(k) == v for k, v in terms.items()))
            result[name] = legs[name] | terms | {"group_limit": decimal_text(limit)}
            if amount:
                if name in receipts and not (name == lookup_symbol and receipts[name].get("status") == "unknown"):
                    _require(amount + 1 <= min(cash, limit))
                # A verified cent stays in cash, never in the remaining group limit.
                gross = amount
                if name in receipts and receipts[name].get("status") == "reconciled":
                    gross = Decimal(receipts[name]["filled_shares"]) * Decimal(receipts[name]["fill_price"])
                    _require(gross.is_finite() and gross > 0 and buy_cost_matches(
                        amount, round(gross, 2), "filled", funded=True, fractional=True))
                cash -= round(gross, 2)
                limit -= max(gross, amount) + 1
    return result


def funded(db, selected, approval, legs, receipts, *, read_power=None, lookup_symbol=None, before_commit=None):
    """Only fresh dispatch supplies read_power. Replay never samples the account."""
    try:
        _require(active(selected))
        proof = _prior(db, selected)
        buys = selected.plan.buys
        if proof is None:
            _require(buys.keys().isdisjoint(receipts))
            if read_power is None:
                return legs  # Sales or preflight may still be pending.
        cash = rc1_funding.cash_after_sales(selected, legs, receipts)
        if proof is None:
            _require(lookup_symbol is None and db.autocommit and db.info.transaction_status == TransactionStatus.IDLE)
            power = read_power(cash)
            proof = _proof(selected, approval, receipts, cash, power)
            with db.transaction():
                db.execute("SET LOCAL synchronous_commit = on")
                saved = db.execute(f"""
                    INSERT INTO {execution.PREFLIGHT} (target_session, plan_request_id, result)
                    VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING result
                """, (selected.plan.target_session, selected.saved["request_id"], Jsonb(proof))).fetchone()
                _require(saved == (proof,))
                if before_commit is not None:
                    before_commit()
        else:
            _require(proof == _proof(selected, approval, receipts, cash, Decimal(proof["buying_power"])))
        terms = _terms(legs, proof, receipts, lookup_symbol)
        enabled = {s: v for s, v in buys.items() if terms[s]["notional"] != "0"}
        rc1_funding._verify_prefix(enabled, terms, receipts, cash, lookup_symbol, funded=True)
        return terms
    except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise PaperReadBlocked("RC1_FUNDING_DISCREPANCY") from None


def sequence(selected, legs):
    """Never send or expect a receipt for an unfunded purchase."""
    return sorted(selected.plan.exits) + [
        name for name in selected.plan.buys if not active(selected) or legs[name]["notional"] != "0"]
