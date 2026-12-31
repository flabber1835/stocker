"""Offline integrated acceptance exercise for the selected market generation only."""
from contextlib import ExitStack
from datetime import date, timedelta
from decimal import Decimal as D, localcontext
import json
from uuid import UUID, uuid4

from psycopg import sql

from aegis_backup import database
from stocker_batch.aegis_books import require
from stocker_batch.postgres import canonical_json

from . import broker, execution, guard, transition, vault


def formation(model):
    """This identity and capital exist only for the deterministic offline test."""
    account, cash = UUID("aaaaaaaa-cccc-4eee-8111-000000000514"), D("1000100")
    inv = transition.Inventory(account=account, cash=cash, power=cash, settled=cash, commitments=D(0),
                               positions=(), previous_exposure=None, as_of=date.fromisoformat(model["close"]),
                               reconciled=True)
    plan = transition.prepare(model, inv, account=account, cap=D("1000000"))
    start, _ = guard.opening_window(plan.close, plan.opening)
    observed = start + timedelta(minutes=1)
    inventory = tuple(guard.Holding(asset=line.asset, symbol=line.symbol, observed=observed, position=D(0),
                                    eligible_fractional_us_equity=True) for line in plan.lines)
    evidence = guard.Evidence(account=account, plan_hash=guard.fingerprint(plan), approved_cap=plan.capital,
                              lineage=plan.lineage, restored_lineage=plan.lineage, observed=observed,
                              market_open=True, held=True, trading=False, incident=False, independent_close=True,
                              roth_active_unrestricted_usd=True, fractional=True, multiplier=1, max_multiplier=1,
                              exclusive=True, reconciled=True, open_orders=0, pending_transfer=False,
                              commitments=D(0), cash=cash, power=cash, settled=cash, inventory=inventory, sales=())
    mandate = execution.Binding(account=account, first=plan.opening, capital=plan.capital, mandate="d" * 64)
    market = vault.Market(close=plan.close, lineage=plan.lineage, shared_sha256=model["shared_sha256"])
    return plan, evidence, mandate, market


class _Peer:
    def __init__(self, plan, evidence, interrupt):
        self.lines = {line.symbol: line for line in plan.lines}
        self.reading = evidence
        self.interrupt = interrupt
        self.posted = {}
        self.cash = evidence.cash
        self.positions = {}
        self.posts = 0

    def transport(self, method, path, body):
        if method == "GET":
            require(path.startswith("/v2/orders:by_client_order_id?client_order_id=") and body is None)
            return self.posted.get(path.split("=")[1], (404, b"{}"))
        require(method == "POST" and path == "/v2/orders")
        self.posts += 1
        raw = json.loads(body)
        key = raw["client_order_id"]
        require(raw["side"] == "buy" and key not in self.posted)
        line = self.lines[raw["symbol"]]
        # Force unequal opening and closing prices without accessing a feed.
        price = line.raw_close * (D("1.05") if self.posts % 2 else D(".95"))
        principal = D(raw["notional"])
        require("qty" not in raw and principal == line.buy - D("1.00"))
        quantity = (principal / price).quantize(D(".000000001"))
        require(quantity > 0 and (quantity * price).quantize(D(".01")) == principal)
        self.positions[line.asset, line.symbol] = quantity
        self.cash -= principal
        require(self.cash >= 0)
        row = dict(raw, id=str(UUID(int=10001 + self.posts)), asset_id=str(line.asset),
                   asset_class="us_equity", order_class="simple", status="filled",
                   filled_qty=format(quantity, "f"), filled_avg_price=format(price, "f"),
                   filled_at=self.reading.observed.isoformat())
        self.posted[key] = 200, canonical_json(row)
        if self.interrupt:
            raise TimeoutError
        return self.posted[key]


def _refuses(operation):
    try:
        operation()
    except ValueError:
        return
    raise ValueError("Expected a held refusal")


def exercise(model, writer, target, interrupted, replay):
    plan, e, binding, market = formation(model)
    now = e.observed
    require(guard.evaluate(plan, e, now).stage == "buy")
    failures = (dict(trading=True), dict(held=False), dict(incident=True), dict(reconciled=False),
                dict(pending_transfer=True), dict(settled=None), dict(commitments=None),
                dict(open_orders=1), dict(independent_close=False), dict(market_open=False),
                dict(multiplier=2), dict(exclusive=False), dict(restored_lineage="0" * 64))
    for change in failures:
        require(guard.evaluate(plan, e.model_copy(update=change), now).stage == "hold")
    require(guard.evaluate(plan, e, now + timedelta(seconds=3)).stage == "hold")
    for db in (writer, target, interrupted, replay):
        execution.initialize(db, binding)
    peer = _Peer(plan, e, False)
    adapter = broker.synthetic(binding.account, peer.transport)
    group = execution.run(writer, binding, plan, e, now, adapter)
    require(group and len(group) == peer.posts == len(plan.lines)
            and all(execution.status(writer, binding, x) == "filled" for x in group))
    require(execution.confirm(writer, binding, plan, cash=peer.cash, holdings=peer.positions))
    _refuses(lambda: execution.run(writer, binding, plan, e, now, adapter))
    require(peer.posts == len(group))
    first = vault.seal(writer, binding, market)
    execution.halt(writer, binding, "exercise")
    anchor, archive = vault.seal(writer, binding, market, previous=first)
    require(anchor.tip.prior == first[0].digest and anchor.tip.sequence == 2)
    _refuses(lambda: vault.recover(target, binding, market, anchor, first[1]))
    _refuses(lambda: vault.recover(target, binding, market, anchor, archive + b"x"))
    vault.recover(target, binding, market, anchor, archive)
    require(execution.lookup(target, binding, plan) == group and execution.halted(target, binding) == "exercise")
    _refuses(lambda: execution.halt(target, binding))
    # Lose the acknowledgement after the first effect. Preserve UNKNOWN on
    # restore, and resolve it under the original writer's stop by GET alone.
    lost = _Peer(plan, e, True)
    wire = broker.synthetic(binding.account, lost.transport)
    commands = execution.run(interrupted, binding, plan, e, now, wire)
    require(commands == group and lost.posts == 1 and execution.status(interrupted, binding, group[0]) == "unknown")
    require(all(execution.status(interrupted, binding, x) == "ready" for x in group[1:]))
    execution.halt(interrupted, binding)
    pending = vault.seal(interrupted, binding, market)
    vault.recover(replay, binding, market, *pending)
    require(execution.status(replay, binding, group[0]) == "unknown")
    def retire():
        return execution.retire_unsent(interrupted, binding, plan, cash=lost.cash,
                                       holdings=lost.positions, open_orders=())

    _refuses(retire)
    require(execution.recover(interrupted, binding, group[0], wire) == "filled" and lost.posts == 1)
    if len(group) > 1:
        require(retire() == group[1:])
        require(all(execution.status(interrupted, binding, x) == "retired" for x in group[1:]))
    else:
        _refuses(retire)
    _refuses(lambda: execution.run(interrupted, binding, plan, e, now, wire))
    require(lost.posts == 1)
    return dict(held=True, trading=False, scenarios=len(failures) + 14)


def drill(model, root, binaries):
    with localcontext() as ctx, database._cluster(root, binaries) as (sock, owner), ExitStack() as stack:
        ctx.prec = 64
        databases = []
        with database._connect(sock, "postgres", owner, readonly=False) as admin:
            for _ in range(4):
                name = "stocker_offline_test_" + uuid4().hex
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                databases.append(stack.enter_context(database._connect(sock, name, owner, readonly=False)))
        return exercise(model, *databases)
