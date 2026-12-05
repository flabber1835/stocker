"""Observed native custody changes, distinct from entitlement and order authority."""
from dataclasses import dataclass
from datetime import date
from fractions import Fraction

FAMILIES = frozenset({("REO", "REOS"), ("REO", "REOC"), ("REO", "REOSC"),
    ("REORG", "WRM"), ("VOF", "VTND"), ("VOF", "VWRT"), ("VOF", "VRGT"), ("VOF", "VEXH")})


def candidate(raw):
    return (raw.get("activity_type"), raw.get("activity_subtype")) in FAMILIES


@dataclass(frozen=True)
class CustodyGroup:
    group: tuple[str, str]
    changes: tuple[tuple[str, Fraction], ...]
    position_date: date
    effective_date: date


def explain_group(item, *, positions, commands, expected, observation, restrictions, eligible):
    """Explain only the complete current quantity equation; keep all named assets restricted."""
    from sentinel.execution.states import IN_FLIGHT

    pair = {}
    for asset, change in item.changes:
        actual = positions.get(asset, ())
        if len(actual) > 1:
            return {}
        ids = {command.security_id for command in commands if command.instrument.broker_id == asset}
        ids.update(position.instrument.security_id for position in actual)
        if len(ids) != 1:
            return {}
        security, = ids
        if security in pair or security in restrictions:
            return {}
        before = Fraction(expected.get(security, 0))
        after = before + change
        if after < 0 or after != (Fraction(actual[0].quantity) if actual else 0):
            return {}
        pair[security] = asset
    affected = tuple(command for command in commands
        if command.security_id in pair or command.instrument.broker_id in pair.values())
    if (any(command.state in IN_FLIGHT or pair.get(command.security_id) != command.instrument.broker_id
            for command in affected)
            or any(order.is_working and (order.instrument.security_id in pair
                or order.instrument.broker_id in pair.values()) for order in observation.orders)
            or not eligible(item, affected, pair)):
        return {}
    reason = "CORPORATE_ACTION_RECEIPT_RESTRICTED: observed custody " + ":".join(item.group)
    return dict.fromkeys(pair, reason)
