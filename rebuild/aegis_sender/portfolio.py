"""Disarmed HTTP transport for the paired portfolio. Only tests can supply a stream."""
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Callable, Literal

from aegis_ira import broker, daily_fees, daily_pair, dispatch, execution, guard, guard_journal
from aegis_ira import order_wire, reentry, vault
from stocker_batch.postgres import canonical_json

from . import connection, opening, sender


@dataclass(frozen=True, slots=True, repr=False)
class _Frame:
    intent: guard_journal.Intent
    request: bytes
    args: tuple[str, str, bytes | None]
    packet: bytes


def _frame(command, method):
    request = order_wire._request(command, method)
    if method == "POST":
        args = method, "/v2/orders", broker.payload(command)
    else:
        sender._check(method == "GET")
        args = method, "/v2/orders:by_client_order_id?client_order_id=" + broker.client_id(command), None
    return _Frame(command, request, args, connection._packet(*args))


def _frames(pin, prepared):
    frames = {}
    entries = []
    for cmd, request in prepared:
        for method in ("GET", "POST"):
            frame = _frame(cmd, method)
            key = cmd.request, method
            sender._check(key not in frames and (method != "POST" or frame.request == request))
            frames[key] = frame
            entries.append((cmd.request, method, sha256(frame.request).hexdigest(), sha256(frame.packet).hexdigest()))
    raw = canonical_json(dict(stage=pin, frames=entries))
    return sha256(b"offline-roth-portfolio-http-v1\0" + raw).hexdigest(), frames


def seal(binding: execution.Binding, plan: guard.Plan, source: reentry.Source) -> str:
    """Commit to the checkpoint and both exact requests for each initial purchase."""
    return _frames(*opening._basket(binding, plan, source))[0]


def seal_next(binding: execution.Binding, plan: guard.Plan, source: reentry.Source, *,
              previous: vault.Anchor, side: Literal["sell", "buy", "idle"]) -> str:
    return _frames(*opening._next(binding, plan, source, previous, side))[0]


def _prepare(stack, frame, approval):
    client = stack.enter_context(connection._opened())
    account = frame.intent.account
    return client, connection._once(client, frame.args, frame.packet, account, approval, framed=True)


def _evidence(raw, extra, frame):
    # No HTTP status attests absence. Preserve contradictory evidence as an incident.
    if type(extra) is order_wire.Absent:
        if raw or frame.args[0] != "GET":
            raise broker.Malformed(raw)
        sender._check(type(extra.account) is type(frame.intent.account) and type(extra.client) is str
                      and extra.account == frame.intent.account and extra.client == broker.client_id(frame.intent))
        return extra
    if extra is not None and type(extra) is not daily_fees.Accrual:
        raise broker.Malformed(raw)
    return order_wire.Reply(raw, accrual=extra)


def _peer(binding, stack, *, approval=None, frames=None):
    """One dispatch step. The lookup can prepare a POST only for that very same unattempted intent."""
    prepared = None

    def exchange(request):
        nonlocal prepared
        cmd, method, probe = dispatch._take_exchange(exchange)
        sender._check(cmd.account == binding.account and type(request) is bytes)
        if frames is None:
            # Restart lookup derives the original request from the attempted delivery alone.
            sender._check(method == "GET" and not probe)
            frame = _frame(cmd, method)
        else:
            frame = frames[cmd.request, method]
        sender._check(cmd == frame.intent and frame.request == request)
        if method == "POST":
            sender._check(not probe and prepared is not None and prepared[0] is frame)
            _, (client, send) = prepared
            prepared = None
        else:
            client, send = _prepare(stack, frame, approval)
        token = sender._current.set((send, cmd.account, approval, method))
        try:
            raw = send(*frame.args)
        finally:
            sender._current.reset(token)
        reply = _evidence(raw, getattr(client, "simulation", None), frame)
        if probe and type(reply) is order_wire.Absent:
            # Connection setup precedes the paired account read and the durable attempt.
            post = frames[cmd.request, "POST"]
            sender._check(prepared is None and post.intent == cmd)
            prepared = post, _prepare(stack, post, approval)
        return reply

    return order_wire.SimulatedOrders(binding.account, exchange, daily=True)


def step(db, binding: execution.Binding, source: reentry.Source, expected: str,
         reader: daily_pair.Reader, clock: Callable[[], datetime], *,
         send_before: datetime, eligible: Callable[[], dispatch.Permission] | None = None) -> str:
    """The existing paired ledger owns the cursor, account gates, attempt and receipt."""
    with ExitStack() as stack:
        def build(pin, prepared):
            approval, frames = _frames(pin, prepared)
            return approval, _peer(binding, stack, approval=approval, frames=frames)

        return opening._step(db, binding, source, expected, reader, clock, send_before, eligible, build)


def lookup_pending(db, binding: execution.Binding, clock: Callable[[], datetime]) -> str:
    """Reconcile one attempted command by GET, even after loss of the stage checkpoint."""
    with ExitStack() as stack:
        return dispatch.lookup_pending(db, binding, _peer(binding, stack), clock)
