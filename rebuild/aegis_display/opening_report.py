"""Read-only Aegis Max PAPER preview for the private dashboard observer.

Use the installed preflight's verification and proposal builders. Keep the
proposal private and return only its public legs. Never activate a projection.
"""

from decimal import Decimal, localcontext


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
    from stocker_batch import aegis_inspection, aegis_paper as paper

    paper._require(db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    return aegis_inspection.inspect(paper, db, client, mandate, authorize, close, collector, _orders)
