"""Certify only a provably empty unclaimed continuation. Synthetic, read-only inputs."""
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import daily_fees, execution as ex, guard, guard_journal as journal, quiet_source, reentry, reentry_reads
from . import capacity, recheck, transition, vault
from .guard_journal import _require


class Policy(guard.Record):
    binding: ex.Binding
    selected: vault.Market
    exclusive: bool
    incident: bool
    held: bool
    trading: bool


def _plan(ledger, binding, prior, model, bill):
    stage, _, receipts, issued = ex._opening(ledger, binding, prior)
    cash, shares, _, complete = journal._inventory(prior, receipts, issued)
    _require(complete and stage != "rotation" and prior.commitments == 0 and shares)
    marks = model["marks"]
    _require(bill.symbol == guard.BILL and str(bill.asset) == marks[guard.BILL]["asset_id"])
    security = {(v["asset_id"], v["symbol"]): k for k, v in marks.items()}
    positions = tuple(transition.Position(asset=a, symbol=s, security=security[str(a), s], quantity=q)
                      for (a, s), q in shares.items())
    # Never infer eligible proceeds from cash, even on a quiet day.
    inv = transition.Inventory(account=binding.account, cash=cash, power=prior.power + cash - prior.cash,
                               settled=guard.ZERO, commitments=guard.ZERO, positions=positions,
                               previous_exposure=prior.exposure, as_of=prior.opening, reconciled=True)
    plan = transition._allocate(model, inv, account=binding.account, cap=binding.capital,
                                reuse_posted=binding.reuse_posted, compound=True)
    ex._bound(binding, plan)
    _require(plan.exposure == prior.exposure and all(line.start and not (line.buy or line.sell)
                                                    for line in plan.lines))
    return plan, shares


def _evidence(plan, snapshot, policy):
    rows = tuple(guard.Holding(asset=p.asset, symbol=p.symbol, position=p.quantity,
                               observed=snapshot.observed, eligible_fractional_us_equity=True)
                 for p in snapshot.positions)
    return guard.Evidence(account=snapshot.account, plan_hash=guard.fingerprint(plan), lineage=plan.lineage,
                          approved_cap=plan.capital, observed=snapshot.observed, market_open=True,
                          held=policy.held, trading=policy.trading, incident=policy.incident,
                          independent_close=True, restored_lineage=policy.selected.lineage,
                          roth_active_unrestricted_usd=True, fractional=True, multiplier=1, max_multiplier=1,
                          exclusive=policy.exclusive, reconciled=True, open_orders=len(snapshot.orders),
                          pending_transfer=snapshot.transfer_planned, commitments=snapshot.commitments,
                          cash=snapshot.cash, power=snapshot.power, settled=guard.ZERO, inventory=rows, sales=())


def _history(ledger, binding, prior):
    # The independent pin covers exactly this locked journal. Include sold
    # lines too, since an earlier entitlement can outlive the position.
    rows = ledger.execute("""
        SELECT opening,body::text FROM roth_execution.openings ORDER BY opening
    """).fetchall()
    plans = tuple(guard.Plan.model_validate_json(body) for _, body in rows)
    _require(plans and plans[-1] == prior)
    for (day, _), plan in zip(rows, plans, strict=True):
        _require(day == plan.opening)
        ex._bound(binding, plan)
    return binding.first, plans


def _record(ledger, binding, source, shared, market, read, clock, policy):
    _require(binding.compound is True and type(source) is reentry.Source
             and binding.order_protocol != daily_fees.PROTOCOL)
    images = ((ledger, recheck.snapshot(ledger)),)
    if ledger.execute("SELECT halt FROM roth_execution.gate").fetchone()[0] is not None:
        return "held"
    market = vault.Market.model_validate(market)
    # A duplicate inquiry conveys no approval, even for an interrupted earlier claim.
    if ledger.execute("SELECT 1 FROM roth_execution.openings WHERE opening>%s", (market.close,)).fetchone():
        return "existing"
    prior = ex._previous(ledger, binding)
    _require(prior and prior.opening == market.close)
    anchor, archive = reentry._pinned(ledger, binding, prior, source, False)
    expected = Policy(binding=binding, selected=market, exclusive=True, incident=False, held=True, trading=False)
    _require(Policy.model_validate(policy()) == expected)
    close = quiet_source.load(shared, market)
    history = _history(ledger, binding, prior) if close.close.supplements else None
    started = clock()
    model, inputs, issuers = quiet_source.check(close, market, prior, started, history=history)
    plan, shares = _plan(ledger, binding, prior, model, source.bill)
    _require(plan.close == market.close and plan.lineage == market.lineage)
    reentry._unchanged(source, anchor, archive, images)
    earliest = clock()
    _require(guard._utc(earliest) and guard.opening_window(plan.close, plan.opening)[1] <= started <= earliest)
    pair = read()
    now = clock()
    snapshot = reentry_reads.verify(pair, plan=plan, number=source.number, bill=source.bill,
                                    earliest=earliest, now=now, quiet=True)
    _require(snapshot.cash == plan.cash and snapshot.power == plan.power and not snapshot.orders
             and shares == {(p.asset, p.symbol): p.quantity for p in snapshot.positions})
    evidence = _evidence(plan, snapshot, expected)
    ex._after_delivery(ledger, prior.opening, evidence, now)
    _require(Policy.model_validate(policy()) == expected and ex._gate(ledger.db, binding) is None)
    reentry._unchanged(source, anchor, archive, images)
    issued = clock()
    _require(guard._utc(issued) and now <= issued)
    _require(quiet_source.check(close, market, prior, issued, history=history) == (model, inputs, issuers))
    event = journal._quiet_stage(
        plan, evidence, issued, prior=prior, anchor=anchor.digest, shared=market.shared_sha256,
        inputs=inputs, issuers=issuers, first=(pair.first_orders.sent, pair.first_orders.received),
        second=(pair.second_orders.sent, pair.second_orders.received), received=pair.clock.received)
    journal._quiet(ledger, event)
    capacity.require_room(ledger, plan, ())
    ex._confirm(ledger, plan, "idle", plan.cash, shares, ())
    reentry._finish(source, anchor, archive, pair, plan, snapshot.observed, issued, clock())
    return "recorded"


def record(db, binding: ex.Binding, source: reentry.Source, shared: Path, market: vault.Market,
           read: Callable[[], reentry_reads.Pair], clock: Callable[[], datetime],
           policy: Callable[[], Policy]) -> str:
    """The source pins the prior ledger. The independent policy selects the new market."""
    return reentry._guarded(db, binding, "quiet",
                            lambda ledger: _record(ledger, binding, source, shared, market, read, clock, policy))
