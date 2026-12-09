"""Shared validation for an observed broker account snapshot."""
from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sentinel.execution.contract import BrokerAccountSnapshot


def _refusal(reason: str):
    from sentinel.paper.model import PaperActivationRefused

    return PaperActivationRefused(reason)


def _inspection_account_or_refuse(
        snapshot: BrokerAccountSnapshot, expected_account: str) -> None:
    """Validate the inspection payload without turning status into authority.

    A blocked or inactive account is useful inspection evidence and is printed
    for the operator. Missing, non-typed, or non-finite fields are not evidence
    at all and therefore refuse the checkpoint.
    """
    if not expected_account:
        raise _refusal(
            "paper-account inspection requires the exact expected account id")
    identity = snapshot.identity
    if not identity.broker or not identity.account_id:
        raise _refusal(
            "paper-account inspection received a malformed account identity")
    if identity.account_id != expected_account:
        raise _refusal(
            f"connected to paper account {identity.account_id}, expected "
            f"{expected_account}")
    values = {
        "equity": snapshot.equity,
        "cash": snapshot.cash,
        "buying_power": snapshot.buying_power,
        "multiplier": snapshot.multiplier,
    }
    malformed_values = [
        name for name, value in values.items()
        if not isinstance(value, Decimal) or not value.is_finite()]
    if malformed_values:
        raise _refusal(
            "paper-account inspection received malformed Decimal fields: "
            + ", ".join(malformed_values))
    if not isinstance(snapshot.status, str) or not snapshot.status.strip():
        raise _refusal(
            "paper-account inspection received a missing account status")
    flags = (
        "trading_blocked", "account_blocked", "trade_suspended_by_user")
    malformed_flags = [
        name for name in flags if type(getattr(snapshot, name)) is not bool]
    if malformed_flags:
        raise _refusal(
            "paper-account inspection received non-boolean block flags: "
            + ", ".join(malformed_flags))
