"""Recover a pinned first basket for one step of the disposable, paired sender."""
from dataclasses import replace
from datetime import datetime
from decimal import localcontext
from hashlib import sha256
import re
from typing import Callable

from aegis_ira import checkpoint, daily_fees, daily_pair, dispatch, execution, guard, guard_journal
from aegis_ira import order_wire, reentry, vault
from stocker_batch.postgres import canonical_json

from . import sender


def _basket(binding, plan, source):
    """Pin deployment-independent test inputs. Only the paired ledger chooses the next order."""
    binding = execution.Binding.model_validate(binding)
    plan = guard.Plan.model_validate(plan)
    sender._check(binding.compound and binding.order_protocol == daily_fees.PROTOCOL
                  and binding.paired_daily == "net-accrual-v1" and plan.opening == binding.first)
    execution._bound(binding, plan)
    sender._check(plan.settled == plan.cash == plan.power == plan.capital == binding.capital
                  and plan.commitments == 0 and all(not q.start and not q.sell and q.buy for q in plan.lines))
    sender._check(type(source) is reentry.Source and type(source.number) is str
                  and re.fullmatch("[A-Za-z0-9]{6,32}", source.number))
    anchor = vault.Anchor.model_validate(source.expected)
    market = vault.Market.model_validate(source.market)
    bill = guard.Asset.model_validate(source.bill)
    sender._check(anchor.tip.account == binding.account and anchor.tip.mandate == binding.mandate
                  and anchor.tip.market == market and market.close == plan.close and market.lineage == plan.lineage
                  and anchor.tip.sequence == anchor.tip.events == 1 and anchor.tip.prior is None
                  and bill.symbol == guard.BILL and bill.asset.int
                  and all((q.symbol == guard.BILL) == (q.asset == bill.asset) for q in plan.lines))
    _, cutoff = guard.opening_window(plan.close, plan.opening)
    digest = guard.fingerprint(plan)
    with localcontext() as context:
        context.prec = 64
        commands = tuple(guard_journal._intents(plan, digest, "buy"))
        identities = [sender._commitment(command, digest, cutoff)[2] for command in commands]
        encoded = tuple((cmd, order_wire._request(cmd, "POST")) for cmd in commands)
    data = canonical_json(dict(binding=binding.model_dump(mode="json"), anchor=anchor.digest,
                               number=source.number, bill=bill.model_dump(mode="json"),
                               instructions=identities, wire=[sha256(raw).hexdigest() for _, raw in encoded]))
    return sha256(b"offline-roth-basket-v1\0" + data).hexdigest(), encoded


def seal(binding: execution.Binding, plan: guard.Plan, source: reentry.Source) -> str:
    """Retain independently after cold qualification, using the original plan."""
    return _basket(binding, plan, source)[0]


def _prepare(binding, source, expected, peer, reader):
    sender._check(type(source) is reentry.Source and type(expected) is str
                  and type(reader) is daily_pair.Reader and type(peer) is order_wire.SimulatedOrders
                  and peer.daily is True and peer.account == binding.account and peer.prepared is None
                  and reader.number == source.number and reader.bill == source.bill)
    anchor = checkpoint._latest(source.objects, source.pins, source.expected)
    sender._check(anchor is not None)
    image, _ = vault._open(binding, anchor, checkpoint._read(source.objects, anchor))
    event, = image.history.history
    sender._check(type(event) is guard_journal.Stage and not image.halt and not image.incidents
                  and not image.confirmed and guard.evaluate(event.plan, event.evidence, event.issued).stage == "buy")
    pin, prepared = _basket(binding, event.plan, source)
    sender._check(pin == expected and event.requests == tuple(cmd.request for cmd, _ in prepared))
    return event.plan, replace(peer, prepared=prepared)


def step(db, binding: execution.Binding, source: reentry.Source, expected: str,
         peer: order_wire.SimulatedOrders, reader: daily_pair.Reader, clock: Callable[[], datetime],
         *, send_before: datetime) -> str:
    """Never infer a cursor from a caller. For recovery without the pin use dispatch.lookup_pending."""
    if not guard._utc(send_before):
        with execution._transaction(db, binding, fixture=True, access="operator") as ledger:
            execution._stop(ledger, "stage_evidence")
        return "held"
    try:
        plan, sealed = _prepare(binding, source, expected, peer, reader)
    except Exception:
        # A local refusal says nothing about an earlier delivery. Keep the first stop.
        with execution._transaction(db, binding, fixture=True, access="operator") as ledger:
            execution._stop(ledger, "checkpoint")
        return "held"
    return dispatch.step(db, binding, plan, sealed, reader, clock, send_before=send_before, stage_source=source)
