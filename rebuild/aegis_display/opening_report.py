"""Read-only Aegis Max PAPER preview for the private dashboard observer.

Use the installed preflight's verification and proposal builders. Keep the
proposal private and return only its public legs. Never activate a projection.
"""

from decimal import Decimal, localcontext


def _formation(paper, db, client, mandate, close, seal):
    """Mirror the empty-account checks in aegis_paper.preflight."""
    day, prior = close.reading.next_open, close.reading.session
    paper._require(not paper.rc1_approval._journal(db, mandate.paper))
    actual = paper.testudo_rehearsal._account(client, mandate.paper)
    paper.rc1_fractional_power._check_power(actual)
    account = paper.rc1_targets.Account(
        account=mandate.paper, session=str(day), price_session=str(prior), balances={},
        cash=str(actual.cash), prior_equity=str(actual.last_equity),
        assets={m.symbol: m.asset_id for m in close.marks.values()},
        quotes={m.symbol: str(m.raw_close) for m in close.marks.values()})
    account = paper.testudo_account._inventory(client, account, mandate.paper, mandate.bill)
    paper.rc1_paper_check.verify_assets(client, account)
    verified = paper.testudo_account.Verified(account, actual.multiplier, actual.buying_power, None)
    saved = paper._formation(mandate, close, verified, seal)
    if paper.paper_morning.utcnow().astimezone(paper.paper_orders.MARKET_ZONE).date() == day:
        observed = paper.v3_broker.observe(client, mandate.paper, day)
        paper._require(not observed.activity and not observed.positions and observed.cash == actual.cash)
    paper._require(actual == paper.testudo_rehearsal._account(client, mandate.paper))
    return verified, saved


def _orders(paper, verified, saved, close, seal):
    proposal = saved["proposal"]
    selected = paper.rc1_preview._compile(proposal, bind_account=False)
    plan = selected.plan
    paper._require(selected.saved == saved and plan.target_session == close.reading.next_open
                   and proposal["testudo_origin"] == seal and proposal["request_id"] == close.lineage
                   and Decimal(proposal["exposure"]) == Decimal(str(close.reading.target))
                   and proposal["account"] == verified.account.model_dump(mode="json")
                   and len(plan.exits) + len(plan.buys) <= 64)
    rows = [dict(symbol=symbol, side="SELL", amount=paper.decimal_text(plan.exits[symbol]),
                 unit="SHARES", conditional=False) for symbol in sorted(plan.exits)]
    if not plan.buys:
        return rows
    band = "testudo_band" in proposal
    conditional = bool(plan.exits)
    paper._require(not band or conditional)
    cash, power = verified.account.cash, verified.buying_power
    if conditional:
        # Report the maximum principal allowed by each gross budget, including
        # the execution engine's headroom. This is a ceiling, never a cash forecast.
        with localcontext() as context:
            context.prec = 64
            ceiling = sum(plan.buys.values())
            if proposal.get("aegis_rounding") == "gross/1":
                # Proceeds could cover the group reserve as well. An exact
                # budget sum alone could hide the last minimum-size buy.
                ceiling += paper.rc1_posted.rounding_buffer(plan.buys, ceiling)
            cash = power = ceiling
    decisions = paper.rc1_posted._decisions(proposal, plan.buys, cash, power)
    for decision in decisions:
        if decision["notional"] != "0":
            # A band ceiling only rules out sub-minimum legs. The actual
            # rebalance depends on posted trims, so leave its size unknown.
            rows.append(dict(symbol=decision["symbol"], side="BUY", amount=None if band else decision["notional"],
                             unit="USD", conditional=conditional))
    return rows


def preview(db, client, mandate, authorize, close, collector):
    """Require the observer's fresh read-only connection and GET-only PAPER client."""
    from stocker_batch import aegis_paper as paper

    paper._require(db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    seal, guard = paper._authority(db, client, mandate, authorize, close, collector)
    day, prior = close.reading.next_open, close.reading.session
    paper._require(not paper.disputes.paper_held(db, db, day))
    with paper.rc1_budget.limited(client), paper.rc1_paper_check.planning_guard(collector, day):
        paper.testudo_rehearsal._clock(client, prior, day)
        if day == mandate.first:
            verified, saved = _formation(paper, db, client, mandate, close, seal)
        else:
            verified, parent = paper.continuation.observe(db, client, mandate, close, preflight=True)
            saved = paper._proposal(mandate, close, verified, seal, parent)
        orders = _orders(paper, verified, saved, close, seal)
        paper.testudo_rehearsal._clock(client, prior, day)
        guard()
        return orders
