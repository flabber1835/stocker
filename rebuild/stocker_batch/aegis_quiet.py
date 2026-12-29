"""Same-day Max recovery of a provably empty continuation. Never dispatch orders."""

from datetime import timedelta, timezone
from urllib.parse import urlencode

from . import aegis_continuation, disputes, execution, paper_coordination, paper_morning, paper_open, paper_orders
from . import rc1_approval, rc1_budget, rc1_preview, rc1_quiet, rc1_reconcile, rc1_supervised, testudo_engine
from .alpaca_paper import PaperReadBlocked
from .planning import closing_calendar


def _require(ok):
    if not ok:
        raise PaperReadBlocked("AEGIS_NO_TRADE_UNPROVEN")


class Reads(paper_orders.GuardedClient):
    """The account is also GET-only at the host boundary."""

    def __init__(self, client, guard, day):
        super().__init__(client, guard, poll=False)
        self.day = day

    def clock(self):
        self.guard()
        cutoff = paper_orders.session_window(self.day)[1]
        end = closing_calendar(self.day).session_close(self.day).to_pydatetime()
        started = paper_orders.monotonic()
        clock = paper_orders.MarketClock.model_validate(self.request("/v2/clock"))
        now = paper_morning.utcnow()
        _require(clock.is_open and clock.next_close == end and abs(now - clock.timestamp) <= timedelta(seconds=2)
                 and cutoff <= min(now, clock.timestamp) <= max(now, clock.timestamp) < end)
        return started + (end - max(now, clock.timestamp)).total_seconds()

    def validate(self, account, terms):
        _require(account.session == self.day and account.account == self.account_id
                 and terms.get("aegis_paper") == "continuation/1" and terms.get("aegis_series")
                 and terms.get("aegis_parent") and terms.get("testudo_origin") and not terms["legs"]
                 and account.price_session == closing_calendar(self.day).previous_session(self.day).date()
                 and not account.migration and not account.reduce_only and not account.recover_from
                 and not account.cash_review and not account.max_delivery and not account.max_rights
                 and account.fractional_history is None and not terms.get("fractional_residuals")
                 and not terms.get("entry_slots") and not terms.get("funding"))


def _issuers(terms, close):
    from . import aegis_succession, rc1_admission

    account = terms["account"]
    held = rc1_admission._equities(account)
    if not held:
        return {}
    bindings = rc1_admission._resolve(rc1_admission._reference(), account, close.instruments, held)
    _require(set(bindings) == held and len({b["issuer"] for b in bindings.values()}) == len(held))
    evidence = dict(terms, issuer_admission=dict(bindings=bindings))
    for ticker, row in bindings.items():
        sid = terms["ownership"][ticker]["security_id"]
        prior = close.market.securities[sid]
        _require(prior.ticker == ticker)
        if prior.issuer_id.startswith("SEC_CIK:"):
            aegis_succession.check(evidence, sid, ticker, prior.issuer_id, row["issuer"])
    return bindings


def record(db, client, mandate, check, close, collector, seal, complete):
    from . import aegis_paper

    window = rc1_quiet.window(mandate)
    day, prior, _, _ = window
    _require(day == close.reading.next_open and prior == close.reading.session and day > mandate.first
             and mandate.recurring and complete is not None and close.reading.exposure == close.reading.target
             and not close.notices and not close.portfolio.band and not close.portfolio.book.entries
             and not any(x.exit_reason for x in close.portfolio.book.holdings))

    def guard():
        check()
        _require(rc1_quiet.window(mandate) == window and not disputes.paper_held(db, db, day))

    # Include canceled and rejected orders, including orders with no fills.
    since = closing_calendar(prior).session_close(prior).to_pydatetime().astimezone(timezone.utc)
    params = urlencode(dict(status="all", limit=1, after=(since - timedelta(seconds=1)).isoformat()))
    reads = Reads(client, guard, day)

    def empty():
        _require(reads.request("/v2/orders?" + params) == [] and not reads.open_orders())

    with rc1_budget.limited(client):
        complete(close)
        deadline = reads.clock()
        empty()
        with db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            verified, parent = aegis_continuation.observe(db, reads, mandate, close, preflight=True)
            account = verified.account
            route = aegis_paper.Projection(collector, mandate, close, verified, seal)
            token = testudo_engine._active.set(route)
            try:
                saved = route.read(prior, account, parent)
            finally:
                testudo_engine._active.reset(token)
            terms = saved["proposal"]
            reads.validate(account, terms)
            selected = rc1_preview.supervised(saved, prior)
            digest = saved["request_id"]
            bindings = _issuers(terms, close)
            _require(terms["exposure"] == parent.saved["proposal"]["exposure"]
                     and terms["ownership"] == parent.saved["proposal"]["ownership"]
                     and not selected.plan.exits and not selected.plan.buys
                     and not rc1_reconcile._session_intents(db, selected.saved["request_id"], day))
            _require(db.execute(f"""
                SELECT FROM {execution.PREFLIGHT} WHERE target_session=%s OR plan_request_id=%s
                UNION ALL SELECT FROM {paper_coordination.APPROVALS} WHERE target_session=%s OR plan_request_id=%s
            """, (day, selected.saved["request_id"], day, selected.saved["request_id"])).fetchone() is None)

        def finish(key):
            # One transaction covers the empty approval, receipt and independent verification.
            _require(rc1_approval.load(db, mandate.paper, day, key) == selected
                     and route.read(prior, account, parent) == saved)
            receipt = dict(target_session=str(day), plan_request_id=selected.saved["request_id"], plan_approval_id=key)
            result = paper_open.record_no_trade(db, db, reads, day, receipt, bind_account=False,
                                                 submission_deadline=deadline)
            _require(result["status"] == "no_trade")
            final = rc1_supervised._verify(db, reads, account, selected, key, day)
            _require(final["status"] == "verified" and final["filled"] == 0)
            _require(_issuers(terms, close) == bindings)
            empty()
            complete(close)
            reads.clock()
            guard()
            _require(not paper_orders.past_deadline(deadline))
            return dict(final, reason="AEGIS_NO_TRADE_VERIFIED")

        guard()
        token = testudo_engine._active.set(route)
        try:
            return rc1_approval.approve(db, reads, route, prior, account, digest,
                                        before_save=guard, finish_quiet=finish)
        finally:
            testudo_engine._active.reset(token)
