"""Shared read-only Max opening checks. The formatter cannot enter execution."""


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


def inspect(paper, db, client, mandate, authorize, close, collector, render):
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
        result = render(paper, verified, saved, close, seal)
        paper.testudo_rehearsal._clock(client, prior, day)
        guard()
        return result
