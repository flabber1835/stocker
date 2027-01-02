"""Independent checkpoints for the held account. No paths, credentials or network."""
from datetime import date
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from pydantic import Field

from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json

from . import execution, execution_recovery
from .guard import Digest, Record
from .guard_journal import Stage


MAGIC = b"AEGIS-ROTH/2\n"
LIMIT = 32 << 20


class Market(Record):
    close: date
    lineage: Digest
    shared_sha256: Digest


class Checkpoint(Record):
    account: UUID
    mandate: Digest
    market: Market
    sequence: Annotated[int, Field(gt=0)]
    events: Annotated[int, Field(gt=0)]
    prior: Digest | None
    journal: Digest


class Anchor(Record):
    tip: Checkpoint
    digest: Digest


def _events(image, market):
    require(image.history is not None and int(market.lineage, 16) and int(market.shared_sha256, 16))
    events = image.history.history
    stages = [event for event in events if isinstance(event, Stage)]
    require(stages and stages[-1].plan.close == market.close and stages[-1].plan.lineage == market.lineage)
    if stages[-1].quiet is not None:
        require(stages[-1].quiet.shared == market.shared_sha256)
    return events


def _open(binding, anchor, data):
    require(type(data) is bytes and len(data) <= LIMIT and data.startswith(MAGIC))
    trusted = Anchor.model_validate(anchor)
    tip = trusted.tip
    require(sha256(data).hexdigest() == trusted.digest and binding.account == tip.account
            and binding.mandate == tip.mandate and (tip.sequence == 1) == (tip.prior is None))
    header, raw = data[len(MAGIC):].split(b"\n", 1)
    require(header == canonical_json(tip.model_dump(mode="json")))
    image = execution_recovery._parse(raw, tip.journal)
    require(image.binding == binding and len(_events(image, tip.market)) == tip.events)
    return image, raw


def _continues(image, old):
    # A status change may add delivery evidence without appending a fill.
    require(old.history.history == image.history.history[:len(old.history.history)]
            and old.incidents == image.incidents[:len(old.incidents)]
            and (old.halt is None or old.halt == image.halt)
            and all(item in image.confirmed for item in old.confirmed))
    deliveries = {item.request: item for item in image.delivery}
    for row in old.delivery:
        current = deliveries.get(row.request)
        require(current and current.client == row.client
                and (not row.retired or current == row)
                and (not row.attempted or current.attempted)
                and (row.attempted_at is None or row.attempted_at == current.attempted_at)
                and (row.seen_at is None or current.seen_at is not None and current.seen_at >= row.seen_at)
                and (not row.cancel or current.cancel)
                and (row.seen is None or current.seen is not None
                     and execution._consistent(row.seen, current.seen, paired=image.binding.paired_daily is not None)))


def seal(db, binding, market: Market, *, previous: tuple[Anchor, bytes] | None = None):
    """Supply the independently stored prior anchor AND its exact archive when advancing."""
    market = Market.model_validate(market)
    raw = execution.capture(db, binding)
    digest = sha256(raw).hexdigest()
    image = execution_recovery._parse(raw, digest)
    events = _events(image, market)
    sequence, prior = 1, None
    if previous is not None:
        anchor, data = previous
        old, _ = _open(binding, anchor, data)
        _continues(image, old)
        additions = events[len(old.history.history):]
        for index, event in enumerate(additions):
            if isinstance(event, Stage) and event.quiet is not None:
                require(len(additions) == 1 and event.quiet.anchor == anchor.digest)
            if isinstance(event, Stage) and event.statement is not None and event.statement.income is not None:
                require(index == 0 and event.statement.income.anchor == anchor.digest)
        if digest == anchor.tip.journal:
            require(market == anchor.tip.market)
            return previous
        require(market.close > anchor.tip.market.close or market == anchor.tip.market)
        sequence, prior = anchor.tip.sequence + 1, anchor.digest
    else:
        require(all(event.plan.opening == binding.first for event in events if isinstance(event, Stage)))
    tip = Checkpoint(account=binding.account, mandate=binding.mandate, market=market, events=len(events),
                     journal=digest, sequence=sequence, prior=prior)
    data = MAGIC + canonical_json(tip.model_dump(mode="json")) + b"\n" + raw
    require(len(data) <= LIMIT)
    return Anchor(tip=tip, digest=sha256(data).hexdigest()), data


def recover(db, binding, market: Market, anchor: Anchor, data: bytes):
    """Require a separate latest anchor and exact restored Shared checkpoint. Never re-arm."""
    _, raw = _open(binding, anchor, data)
    require(Market.model_validate(market) == anchor.tip.market)
    result = execution.restore(db, binding, raw, anchor.tip.journal)
    require(result == {"restored": True, "held": True, "trading": False}
            and execution.capture(db, binding) == raw)
    return result
