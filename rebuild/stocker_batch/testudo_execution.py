"""Non-dispatchable Testudo inputs for the rebuild's fractional opening engine."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction
from hashlib import sha256
import json
from uuid import UUID

from . import rc1_posted, rc1_preview, rc1_targets, testudo_band
from .execution import OpeningPlan
from .planning import decimal_text
from .postgres import canonical_json
from .testudo_daily import Snapshot
from .testudo_scaling import Mark
from .v3_allocation import BILL
from .wealth_v3 import Market


def _require(ok):
    if not ok:
        raise ValueError("unverified Testudo opening evidence")


@dataclass(frozen=True, repr=False)
class Proposal:
    payload: bytes

    @property
    def digest(self) -> str:
        return sha256(self.payload).hexdigest()

    @property
    def plan(self) -> OpeningPlan:
        return rc1_preview._compile(json.loads(self.payload), bind_account=False).plan


def _power(account, multiplier, buying_power):
    _require(isinstance(multiplier, Decimal) and multiplier == 1 and isinstance(buying_power, Decimal)
             and buying_power.is_finite() and buying_power >= 0
             and abs(Fraction(account.cash) - Fraction(buying_power)) <= 1)


def _validate(snapshot, market, marks, account, nav):
    book = snapshot.portfolio.book
    lots = (*book.holdings, *book.entries)
    ids = {lot.security_id for lot in lots}
    _require(book.initialized and snapshot.portfolio.elapsed >= 126 and not book.pending
             and market.session == book.session == account.price_session and not market.miss
             and snapshot.decision.next_open == account.session and not account.reduce_only
             and not account.migration and not account.recover_from
             and ids.isdisjoint({BILL, "SENTINEL:BIL"}) and marks.keys() == ids | {BILL}
             and marks[BILL].symbol == BILL and len(ids) == len(lots) == len({h.issuer_id for h in lots})
             and len(account.assets) == len(marks)
             and all(v.session == book.session for v in marks.values())
             and account.assets == {m.symbol: m.asset_id for m in marks.values()}
             and account.quotes == {m.symbol: m.raw_close for m in marks.values()})
    for lot in lots:
        row, mark = market.securities.get(lot.security_id), marks[lot.security_id]
        _require(row and row.issuer_id == lot.issuer_id and row.ticker == mark.symbol
                 and row.raw_close == mark.raw_close)
    value = book.cash + sum(c.amount for c in book.claims)
    for lot in book.holdings:
        value += lot.shares * marks[lot.security_id].raw_close
    _require(isinstance(nav, Decimal) and nav.is_finite() and value == nav
             and float(nav) == snapshot.signals.navs[-1])
    _require(testudo_band.propose(book, market.securities, nav, snapshot.portfolio.elapsed)
             == snapshot.portfolio.band)


def _trims(band, account, symbols, proposal):
    """Only the trim side is known before sales. Never authorize a top-up from old cash."""
    _require(not proposal["legs"] and not account.fractional_history)
    mean = sum(band.weights) / len(band.weights)
    orders, deficits = [], {}
    for sid, weight in zip(band.order, band.weights, strict=True):
        name = symbols[sid]
        held = account.balances[name]
        if weight > mean:
            fraction = Decimal(str((weight - mean) / weight))
            sale = ((held * fraction * 10**9) // 1).scaleb(-9)
            if sale:
                orders.append(dict(security_id=sid, shares=decimal_text(sale), retain=decimal_text(held - sale)))
        elif weight < mean:
            deficits[name] = decimal_text(Decimal(str(mean - weight)))
    if orders:
        _require(deficits)
        proposal.update(legs=rc1_targets._legs(orders, symbols, account), deficits=deficits)


def prepare(snapshot: Snapshot, market: Market, marks: dict[str, Mark], account: rc1_targets.Account, *,
            expected_account: UUID, shadow_nav: Decimal, prior_exposure: Decimal | None,
            multiplier: Decimal, buying_power: Decimal) -> Proposal:
    """Accept independently reconciled account and security evidence. Return only a preview."""
    snapshot = Snapshot.model_validate_json(snapshot.model_dump_json())
    market = Market.model_validate_json(market.model_dump_json())
    account = rc1_targets.Account.model_validate_json(account.model_dump_json())
    marks = {sid: Mark.model_validate(v) for sid, v in marks.items()}
    _require(account.account == expected_account and account.account.int and
             (prior_exposure is None or isinstance(prior_exposure, Decimal) and prior_exposure in (0, Decimal(".55"), 1)))
    _power(account, multiplier, buying_power)
    book = snapshot.portfolio.book
    target = snapshot.decision.target
    symbols = {sid: m.symbol for sid, m in marks.items() if sid != BILL}
    resize = prior_exposure != target
    with localcontext() as ctx:
        ctx.prec = 64
        _validate(snapshot, market, marks, account, shadow_nav)
        inputs = dict(shadow_book=book.model_dump(mode="json"), close_session=str(book.session),
                      target_session=str(account.session), action_tickers=symbols, shadow_nav=str(shadow_nav),
                      prior_exposure=prior_exposure or Decimal(0), target_core_exposure=decimal_text(target),
                      resize_snapshot=market.model_dump_json() if resize else None)
        if prior_exposure is None:
            _require(not account.cash_review and not snapshot.portfolio.band)
            inputs["formation"] = dict(cash=decimal_text(account.cash))
        missing = {}
        terms = rc1_targets._fractional(inputs, account, {k: str(m.asset_id) for k, m in marks.items()}, missing)
        _require(not missing)
        if snapshot.portfolio.band and target:
            _require(not resize)
            _trims(snapshot.portfolio.band, account, symbols, terms)
    evidence = dict(snapshot=snapshot.model_dump(mode="json"), market=market.model_dump(mode="json"),
                    account=account.model_dump(mode="json"), prior=None if prior_exposure is None else str(prior_exposure),
                    nav=str(shadow_nav), multiplier=str(multiplier), power=str(buying_power),
                    marks={k: v.model_dump(mode="json") for k, v in marks.items()})
    key = sha256(b"testudo-execution/1\0" + canonical_json(evidence)).hexdigest()
    proposal = dict(testudo=key, session=str(account.session), exposure=decimal_text(target),
                    account=evidence["account"], **terms)
    result = Proposal(canonical_json(proposal))
    _require(result.plan.target_session == account.session)
    return result


def funding(proposal: Proposal, *, expected_digest: str, account: rc1_targets.Account,
            multiplier: Decimal, buying_power: Decimal) -> OpeningPlan:
    """Apply independently verified post-sale balances and buying power to this exact preview."""
    _require(proposal.digest == expected_digest)
    terms = json.loads(proposal.payload)
    before = rc1_targets.Account.model_validate(terms["account"])
    account = rc1_targets.Account.model_validate_json(account.model_dump_json())
    _power(account, multiplier, buying_power)
    positions = before.balances.copy()
    for leg in terms["legs"]:
        if "shares" in leg:
            positions[leg["symbol"]] = Decimal(leg["retain"])
    _require(before.model_copy(update={"cash": account.cash, "balances": account.balances}) == account
             and account.cash >= before.cash
             and {k: v for k, v in positions.items() if v} == account.balances)
    plan = proposal.plan
    _require(plan.exits or account.cash == before.cash)
    cash, power, buys = account.cash, buying_power, plan.buys
    if "deficits" in terms:
        _require(plan.exits and not buys)
        with localcontext() as ctx:
            ctx.prec = 64
            cash = power = max(Decimal(0), min(cash, power) - before.cash)
        deficits = {name: Fraction(v) for name, v in terms["deficits"].items()}
        priority = sorted(deficits, key=lambda name: terms["ownership"][name]["security_id"])
        total = sum(deficits.values())
        buys = {name: Decimal(f"{Fraction(cash) * deficits[name] * 100 // total}e-2") for name in priority}
    rows = rc1_posted._decisions(terms, buys, cash, power) if buys else []
    return OpeningPlan(target_session=str(account.session), exits={},
                       buys={row["symbol"]: row["notional"] for row in rows if row["notional"] != "0"})
