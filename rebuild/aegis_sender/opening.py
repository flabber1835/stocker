"""Recover a pinned stage for one step of the disposable, paired sender."""
from dataclasses import replace
from datetime import datetime
from decimal import localcontext
from hashlib import sha256
import re
from typing import Callable, Literal

from aegis_ira import checkpoint, daily_fees, daily_pair, dispatch, execution, guard, guard_journal
from aegis_ira import order_wire, reentry, vault
from stocker_batch.postgres import canonical_json

from . import sender


def _basket(binding, plan, source, *, event=None):
    """Pin deployment-independent test inputs. Only the paired ledger chooses the next order."""
    binding = execution.Binding.model_validate(binding)
    plan = guard.Plan.model_validate(plan)
    sender._check(binding.compound and binding.order_protocol == daily_fees.PROTOCOL
                  and binding.paired_daily == "net-accrual-v1")
    execution._bound(binding, plan)
    sender._check(type(source) is reentry.Source and type(source.number) is str
                  and re.fullmatch("[A-Za-z0-9]{6,32}", source.number))
    anchor = vault.Anchor.model_validate(source.expected)
    market = vault.Market.model_validate(source.market)
    bill = guard.Asset.model_validate(source.bill)
    sender._check(anchor.tip.account == binding.account and anchor.tip.mandate == binding.mandate
                  and anchor.tip.market == market and market.close == plan.close and market.lineage == plan.lineage
                  and plan.commitments == 0
                  and bill.symbol == guard.BILL and bill.asset.int
                  and all((q.symbol == guard.BILL) == (q.asset == bill.asset) for q in plan.lines))
    _, cutoff = guard.opening_window(plan.close, plan.opening)
    digest = guard.fingerprint(plan)
    if event is None:
        # execution._bound already verifies settled cash and every initial line.
        sender._check(plan.opening == binding.first and anchor.tip.sequence == anchor.tip.events == 1
                      and anchor.tip.prior is None)
        side, sales = "buy", ()
    else:
        sender._check(plan.opening > binding.first and anchor.tip.sequence > 1 and anchor.tip.prior
                      and plan == event.plan and guard.fingerprint(event.plan) == digest)
        side = guard.evaluate(plan, event.evidence, event.issued).stage
        sender._check(side in ("sell", "buy", "idle"))
        sales = event.evidence.sales
    with localcontext() as context:
        context.prec = 64
        commands = tuple(guard_journal._intents(plan, digest, side, sales=sales))
        sender._check(bool(commands) == (side != "idle"))
        identities = [sender._commitment(command, digest, cutoff)[2] for command in commands]
        encoded = tuple((cmd, order_wire._request(cmd, "POST")) for cmd in commands)
    data = dict(binding=binding.model_dump(mode="json"), anchor=anchor.digest,
                number=source.number, bill=bill.model_dump(mode="json"),
                instructions=identities, wire=[sha256(raw).hexdigest() for _, raw in encoded])
    domain = b"offline-roth-basket-v1\0"
    if event is not None:
        domain = b"offline-roth-stage-v1\0"
        data.update(plan=digest, prior=anchor.tip.prior, side=side, cutoff=cutoff.isoformat())
    return sha256(domain + canonical_json(data)).hexdigest(), encoded


def seal(binding: execution.Binding, plan: guard.Plan, source: reentry.Source) -> str:
    """Retain independently after cold qualification, using the original plan."""
    return _basket(binding, plan, source)[0]


def _claimed(binding, source):
    anchor = checkpoint._latest(source.objects, source.pins, source.expected)
    sender._check(anchor is not None)
    image, _ = vault._open(binding, anchor, checkpoint._read(source.objects, anchor))
    event = image.history.history[-1]
    sender._check(type(event) is guard_journal.Stage and not image.halt and not image.incidents
                  and event.quiet is None and event.recovery is None)
    return anchor, image, event


def seal_next(binding: execution.Binding, plan: guard.Plan, source: reentry.Source, *,
              previous: vault.Anchor, side: Literal["sell", "buy", "idle"]) -> str:
    """Seal only the newly claimed group, after independently verifying its cold restore."""
    return _next(binding, plan, source, previous, side)[0]


def _next(binding, plan, source, previous, side):
    sender._check(type(source) is reentry.Source and type(side) is str)
    previous = vault.Anchor.model_validate(previous)
    anchor, image, event = _claimed(binding, source)
    sender._check(anchor.tip.prior == previous.digest and anchor.tip.sequence == previous.tip.sequence + 1
                  and side == guard.evaluate(event.plan, event.evidence, event.issued).stage)
    old, _ = vault._open(binding, previous, checkpoint._read(source.objects, previous))
    vault._continues(image, old)
    sender._check(len(image.history.history) > len(old.history.history))
    prior = next(e for e in reversed(old.history.history) if isinstance(e, guard_journal.Stage))
    today = [c.stage for c in image.confirmed if c.opening == plan.opening]
    if side == "buy" and any(line.sell for line in plan.lines):
        # A sale checkpoint and the subsequent purchase checkpoint share a plan.
        sender._check(prior.plan == plan and previous.tip.market == anchor.tip.market
                      and guard.evaluate(plan, prior.evidence, prior.issued).stage == "sell"
                      and today == ["rotation"] and event.evidence.sales)
    else:
        sender._check(not today and not event.evidence.sales and prior.plan.opening == plan.close
                      and len(image.history.history) == len(old.history.history) + 1
                      and any(c.opening == plan.close and c.stage != "rotation" for c in old.confirmed))
    pin, prepared = _basket(binding, plan, source, event=event)
    sender._check(event.requests == tuple(cmd.request for cmd, _ in prepared))
    return pin, prepared


def _prepare(binding, source, expected, reader, build):
    sender._check(type(source) is reentry.Source and type(expected) is str
                  and type(reader) is daily_pair.Reader
                  and reader.number == source.number and reader.bill == source.bill)
    _, image, event = _claimed(binding, source)
    if event.plan.opening == binding.first:
        sender._check(not image.confirmed and guard.evaluate(event.plan, event.evidence, event.issued).stage == "buy")
        pin, prepared = _basket(binding, event.plan, source)
    else:
        pin, prepared = _basket(binding, event.plan, source, event=event)
    sender._check(event.requests == tuple(cmd.request for cmd, _ in prepared))
    approval, peer = build(pin, prepared)
    sender._check(type(approval) is str and approval == expected and type(peer) is order_wire.SimulatedOrders
                  and peer.daily is True and peer.account == binding.account and peer.prepared is None)
    return event.plan, replace(peer, prepared=prepared)


def step(db, binding: execution.Binding, source: reentry.Source, expected: str,
         peer: order_wire.SimulatedOrders, reader: daily_pair.Reader, clock: Callable[[], datetime],
         *, send_before: datetime, eligible: Callable[[], dispatch.Permission] | None = None) -> str:
    """Never infer a cursor from a caller. For recovery without the pin use dispatch.lookup_pending."""
    return _step(db, binding, source, expected, reader, clock, send_before, eligible,
                 lambda pin, prepared: (pin, peer))


def _step(db, binding, source, expected, reader, clock, send_before, eligible, build):
    if not guard._utc(send_before):
        with execution._transaction(db, binding, fixture=True, access="operator") as ledger:
            execution._stop(ledger, "stage_evidence")
        return "held"
    try:
        plan, sealed = _prepare(binding, source, expected, reader, build)
    except Exception:
        # A local refusal says nothing about an earlier delivery. Keep the first stop.
        with execution._transaction(db, binding, fixture=True, access="operator") as ledger:
            execution._stop(ledger, "checkpoint")
        return "held"
    return dispatch.step(db, binding, plan, sealed, reader, clock, send_before=send_before, stage_source=source,
                         eligible=eligible)
