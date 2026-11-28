"""Choose the legal denomination without changing an attempted command."""
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
import json

from sentinel.execution import fractional_progress, journal
from sentinel.execution.contract import BrokerAssetRules, Side
from sentinel.execution.guarded import BrokerAuthorityRefused, OrderEvidenceNotReady
from sentinel.execution.market_buy_policy import MARKET_BUY_BUFFER_BPS
from sentinel.execution.numeric import exact_decimal
from sentinel.execution.opening_prices import QUOTE_SOURCE, RegularQuotes
from sentinel.execution.states import CommandState as S


def _attach_rules(delta, rules):
    evidence = json.dumps({"fractionable": rules.fractionable,
        "asset_id": rules.instrument.broker_id, "observed_at": rules.observed_at.isoformat()}, sort_keys=True)
    return replace(delta, detail="asset trading rules: " + evidence)


def _whole_sale(delta):
    whole = Decimal(Fraction(delta.quantity) // 1)
    residual = "FRACTIONAL_SELL_RESIDUAL: " + str(exact_decimal(Fraction(delta.quantity) - Fraction(whole)))
    concrete = (replace(delta, remaining=whole.copy_negate(),
        desired=exact_decimal(Fraction(delta.held) - Fraction(whole))) if whole else None)
    return concrete, residual


async def choose_live_sale(broker, *, delta, instrument):
    """Allow a smaller vested SELL only on fresh, explicitly whole-share rules."""
    if delta.side is not Side.SELL:
        raise ValueError("LIVE whole-share fallback accepts only a reduction")
    if delta.quantity == delta.quantity.to_integral_value():
        return delta, None
    try:
        rules = await broker.asset_rules(instrument=instrument)
        if type(rules) is not BrokerAssetRules:
            raise ValueError("exact native asset rules are required")
        rules.require_current(instrument, datetime.now(timezone.utc))
    except BrokerAuthorityRefused:
        raise
    except Exception as exc:
        raise OrderEvidenceNotReady(f"current fractional eligibility unavailable: {exc}") from exc
    if rules.fractionable:
        return delta, None
    return _whole_sale(_attach_rules(delta, rules))


async def choose(broker, *, conn, deployment, projection, delta, instrument, reserved=None):
    """Return the concrete amount and any explicit unsellable share residual."""
    try:
        sizing_rules = getattr(broker, "sizing_asset_rules", None)
        rules = await sizing_rules(instrument) if sizing_rules is not None else await broker.asset_rules(instrument=instrument)
        if not isinstance(rules, BrokerAssetRules) or rules.instrument != instrument:
            raise ValueError("asset rules do not describe the selected native instrument")
    except Exception as exc:
        raise OrderEvidenceNotReady(f"current fractional eligibility unavailable: {exc}") from exc
    delta = _attach_rules(delta, rules)
    residual = None
    if delta.side is Side.SELL:
        if not rules.fractionable and delta.quantity != delta.quantity.to_integral_value():
            delta, residual = _whole_sale(delta)
            if delta is None:
                raise OrderEvidenceNotReady(residual)
        return delta, residual
    if reserved is not None:
        if reserved.side is not Side.BUY or reserved.instrument != instrument:
            raise OrderEvidenceNotReady('reserved purchase changed its native instrument')
        if reserved.notional is not None:
            if (not rules.fractionable or delta.notional is None
                    or reserved.notional > delta.notional):
                raise OrderEvidenceNotReady('original reservation exceeds the current eligible dollar allocation')
            return replace(delta, notional=reserved.notional), None
        if delta.notional is None and delta.quantity != reserved.quantity:
            raise OrderEvidenceNotReady('original reservation differs from the remaining share obligation')
        return replace(delta, notional=None, remaining=reserved.quantity,
            desired=exact_decimal(Fraction(delta.held) + Fraction(reserved.quantity))), None
    if delta.notional is None or rules.fractionable:
        return delta, None
    attempted = [c for c in journal.load_commands(conn, deployment, plan_id=projection.plan_id,
                 security_id=delta.security_id) if c.state not in {S.PLANNED, S.SUPERSEDED}]
    if attempted:
        raise OrderEvidenceNotReady("fractional eligibility changed after an attempted dollar purchase; retain its obligation")
    quote = await broker.opening_prices(session=projection.through_session,
        instruments={delta.security_id: instrument})
    if (not isinstance(quote, RegularQuotes) or quote.source != QUOTE_SOURCE
            or quote.session != projection.through_session
            or quote.broker_ids.get(delta.security_id) != instrument.broker_id
            or quote.symbols.get(delta.security_id) != instrument.symbol
            or delta.security_id not in quote.prices):
        raise OrderEvidenceNotReady("whole-share fallback requires a fresh native IEX quote")
    unit = Fraction(quote.prices[delta.security_id]) * Fraction(10000 + MARKET_BUY_BUFFER_BPS, 10000)
    quantity = Decimal(Fraction(delta.notional) // unit)
    if quantity == 0:
        raise OrderEvidenceNotReady("BELOW_WHOLE_SHARE: allocation cannot fund one fallback share")
    return replace(delta, notional=None, remaining=quantity,
                   desired=exact_decimal(Fraction(delta.held) + Fraction(quantity))), None
