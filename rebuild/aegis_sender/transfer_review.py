"""Offline comparison only. Never supplies settlement, eligibility or permission to trade."""
from datetime import datetime
from decimal import localcontext
from hashlib import sha256
from zoneinfo import ZoneInfo

from pydantic import ConfigDict, Field

from aegis_ira import guard, inventory, suspension_study as study
from stocker_batch.postgres import canonical_json


class Sample(guard.Record):
    """A separate synthetic journal and two simulated reads covering the same interval."""
    model_config = ConfigDict(hide_input_in_errors=True)
    step: study.Step = Field(repr=False)
    first: inventory.Read = Field(repr=False)
    second: inventory.Read = Field(repr=False)
    planned: bool | None
    fills: tuple[inventory.FilledOrder, ...] = Field(max_length=100, repr=False)


def _require(ok):
    if not ok:
        raise ValueError("Unverified transfer comparison")


def digest(history: tuple[Sample, ...]) -> str:
    """Retain independently. The study's own chain does not cover the paired reads."""
    _require(type(history) is tuple and 0 < len(history) <= 512)
    pin = sha256(b"offline-roth-transfer-review/1\0")
    for sample in history:
        pin.update(canonical_json(Sample.model_validate(sample).model_dump(mode="json")))
    return pin.hexdigest()


def _activities(snapshot, fills, positions, used):
    # This small exercise admits one complete fill per order. No inferred partial proceeds.
    rows = tuple(a for a in snapshot.activities if type(a) is inventory.Fill)
    _require(len(rows) == len(fills))
    inventory.verify_fills(snapshot.model_copy(update={"activities": rows}), fills)
    trades = {o.order: o for o in fills}
    ledger = []
    # Inventory canonicalizes by activity ID. Financial chronology must use the event timestamps.
    def timestamp(item):
        return item.executed if type(item) is inventory.Fill else item.created

    previous = snapshot.since
    observed_day = snapshot.observed.astimezone(ZoneInfo("America/New_York")).date()
    for item in sorted(snapshot.activities, key=timestamp):
        if type(item) is inventory.Fill:
            order = trades[item.order]
            _require(item.order not in used and item.offset_ns == 0 and previous < order.sent <= item.executed)
            used.add(item.order)
            key = order.asset, order.symbol
            qty = positions.get(key, guard.ZERO)
            left = qty + order.quantity if order.side == "buy" else qty - order.quantity
            _require(left >= 0)
            if left:
                positions[key] = left
            else:
                positions.pop(key)
            kind, at, amount = order.side.upper(), item.executed, order.gross
        else:
            _require(item.kind in ("CSD", "CSW", "DIV", "FEE") and item.created_offset_ns == 0
                     and item.effective <= observed_day)
            kind, at = item.kind, item.created
            amount = -item.net if kind in ("CSW", "FEE") else item.net
        ledger.append(study.Activity(key=item.key, at=at, kind=kind, amount=amount))
        previous = at
    _require(positions == {(p.asset, p.symbol): p.quantity for p in snapshot.positions})
    return tuple(ledger)


def _pair(sample, number, assets, positions, used):
    step = sample.step
    facts = step.first.facts
    first, second = sample.first, sample.second
    _require(first.started == step.first.at and first.received < second.started
             and second.received == step.second.at and sample.planned is False)
    snapshot = inventory.compare(first, second, account=facts.scope.account, number=number,
                                 assets=assets, now=step.second.at, since=facts.since,
                                 transfer_planned=sample.planned)
    for read in first, second:
        value = inventory._amount(read.account["long_market_value"])
        _require((value > 0 if snapshot.positions else value == 0)
                 and inventory._amount(read.account["equity"]) == snapshot.cash + value)
        # A missing pair is the only candidate exception. Explicit null is not an omission.
        for field in ("pending_transfer_in", "pending_transfer_out"):
            _require(field not in read.account or read.account[field] is not None)
        for page in read.pages:
            for row in page.rows:
                if row["activity_type"] in ("CSD", "CSW"):
                    _require(row["status"] == "executed" and row["currency"] == "USD"
                             and row.get("asset_id") is row.get("symbol") is row.get("order_id") is None)
    _require(snapshot.pending_transfer_in == facts.pending_in and snapshot.pending_transfer_out == facts.pending_out
             and snapshot.cash == facts.cash and snapshot.power == facts.power
             and not snapshot.orders and facts.no_positions == (not snapshot.positions)
             and all(p.quantity == p.available for p in snapshot.positions)
             and snapshot.accrued_fees == snapshot.pending_reg_taf_fees == snapshot.intraday_adjustments == 0)
    _require(_activities(snapshot, sample.fills, positions, used) == step.ledger)


def compare(origin: study.Scope, history: tuple[Sample, ...], *, current: study.Scope, since: datetime,
            number: str, assets: tuple[guard.Asset, ...], expected: str, now: datetime) -> study.Result:
    """Compare fresh, disjoint, adjacent intervals against independent scope and history pins."""
    try:
        with localcontext() as ctx:
            ctx.prec = 64
            _require(type(history) is tuple and 0 < len(history) <= 512 and type(expected) is str)
            samples = tuple(Sample.model_validate(item) for item in history)
            steps = tuple(item.step for item in samples)
            _require(guard._utc(since) and steps[0].first.facts.since == since
                     and steps[-1].first.facts.scope == study.Scope.model_validate(current))
            # The independent pin includes the entire study chain and both account reads.
            _require(digest(samples) == expected)
            result = study.compare(origin, steps, expected=study.digest(steps[-1]), now=now)
            _require(result.finding != "stopped")
            positions, used = {}, set()
            for sample in samples:
                _pair(sample, number, assets, positions, used)
            return result
    except Exception:
        return study.Result(finding="stopped")
