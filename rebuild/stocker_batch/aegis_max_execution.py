"""Offline fractional rehearsal from one verified Aegis Max close. No authority or IO."""

from dataclasses import asdict, dataclass
from decimal import Decimal, localcontext
from hashlib import sha256
import json
from math import isfinite
import re
from uuid import UUID

from . import aegis_max as am, rc1_fractional_continuation, rc1_fractional_sizing, rc1_fractional_targets
from . import rc1_fractional_history, rc1_preview, rc1_targets, testudo, testudo_execution, testudo_opening
from .execution import OpeningPlan
from .planning import closing_calendar, decimal_text
from .postgres import canonical_json
from .testudo_scaling import Mark
from .v3_allocation import BILL
from .wealth_v3 import Market


def _require(ok):
    if not ok:
        raise ValueError("unverified Aegis Max opening evidence")


def _decision(reading, portfolio, prior):
    day = portfolio.book.session
    _require(type(reading) is am.Reading and reading.session == day
             and reading.next_open == closing_calendar(day).next_session(day).date()
             and all(type(v) is float and isfinite(v) and 0 <= v <= 1
                     for v in (reading.exposure, reading.target))
             and (prior is None or isinstance(prior, Decimal) and prior == Decimal(str(reading.exposure))))
    return Decimal(str(reading.target))


def simulate(reading: am.Reading, prior: testudo.Portfolio, close_market: Market, market: Market,
             account: testudo_opening.Account, *, bill_close: Decimal, bill_open: Decimal,
             bill_per_share: Decimal, shadow_nav: Decimal | None = None) -> testudo_opening.Result:
    """Rehearse at the consecutive opening using posted cash and raw quotes only."""
    prior = testudo.Portfolio.model_validate_json(prior.model_dump_json())
    account = testudo_opening.Account.model_validate(account)
    target = _decision(reading, prior, account.exposure)
    close_market = Market.model_validate_json(close_market.model_dump_json())
    market = Market.model_validate_json(market.model_dump_json())
    _require(not close_market.miss and (shadow_nav is None or isinstance(shadow_nav, Decimal)
                                       and shadow_nav.is_finite() and shadow_nav > 0))
    return testudo_opening._simulate(prior, close_market, market, account, target=target,
                                     next_open=reading.next_open, expected_nav=shadow_nav,
                                     bill_close=bill_close, bill_open=bill_open, bill_per_share=bill_per_share)


@dataclass(frozen=True, repr=False)
class Preview:
    payload: bytes

    @property
    def digest(self) -> str:
        return sha256(self.payload).hexdigest()

    @property
    def plan(self) -> OpeningPlan:
        terms = json.loads(self.payload)
        _require("aegis_max" in terms and "testudo" not in terms)
        return rc1_preview._compile(terms, bind_account=False).plan


def _terms(portfolio, account, marks, nav, prior, target):
    """Each missing lot needs exact evidence of an unspent budget in the same episode."""
    book = portfolio.book
    names = {sid: mark.symbol for sid, mark in marks.items() if sid != BILL}
    inputs = dict(shadow_book=book.model_dump(mode="json"), action_tickers=names,
                  target_session=str(account.session), close_session=str(book.session))
    identities = {k: str(m.asset_id) for k, m in marks.items()}
    symbols = rc1_targets._symbols(inputs, account, identities)
    ownership = rc1_fractional_continuation.ownership(inputs, account.assets)
    balances = {sid: account.balances[t] for sid, t in symbols.items() if t in account.balances}
    resize = target != prior
    carry, omitted = {}, set()
    if prior is None:
        _require(not balances and account.prior_equity == account.cash > 0 and account.fractional_history is None)
    else:
        owned = {lot.security_id for lot in book.holdings} if prior else set()
        expected = owned | ({BILL} if prior < 1 else set())
        _require(balances.keys() <= expected)
        if account.fractional_history is not None:
            history = rc1_fractional_history.MaxHistory.model_validate(account.fractional_history)
            _require(history.exposure == decimal_text(prior))
            amounts = rc1_fractional_continuation._continued(
                history.remaining, history.ownership, ownership, prior, target)
            carry = {ownership[name]["security_id"]: value for name, value in amounts.items()}
            for sid in expected - balances.keys() - carry.keys():
                name = symbols[sid]
                owner = history.ownership.get(name)
                _require(name in history.remaining and owner and owner["security_id"] == sid
                         and owner["asset_id"] == identities[sid] and (resize or name not in ownership))
                if not resize:
                    omitted.add(sid)
        else:
            _require(balances.keys() == expected)
    allocation = rc1_fractional_sizing._allocate(
        book, nav, target, cash=account.cash, balances=balances, resize=resize, carry=carry,
        omitted=frozenset(omitted), max_episodes=True,
        quotes={sid: mark.raw_close for sid, mark in marks.items()})
    if portfolio.band and target and carry:
        _require(not resize and not omitted and not allocation.retain and not allocation.entry_slots
                 and allocation.budgets == carry and amounts == history.remaining)
        terms = dict(legs=[], ownership=ownership, entry_slots={},
                     max_band_basis=portfolio.band.model_dump(mode="json"))
        testudo_execution._trims(portfolio.band, account, names, terms, deferred=frozenset(carry))
        return terms
    terms = rc1_fractional_targets._proposal(account, target, symbols, ownership, balances, allocation, omitted)
    if portfolio.band and target:
        _require(not resize)
        testudo_execution._trims(portfolio.band, account, names, terms)
    return terms


def prepare(reading: am.Reading, prior: testudo.Portfolio, market: Market, marks: dict[str, Mark],
            account: rc1_targets.Account, *, expected_account: UUID, shadow_nav: Decimal,
            prior_exposure: Decimal | None, multiplier: Decimal, buying_power: Decimal,
            lineage: str) -> Preview:
    """Bind a reconciled opening observation to the caller's verified replay digest."""
    prior = testudo.Portfolio.model_validate_json(prior.model_dump_json())
    target = _decision(reading, prior, prior_exposure)
    market = Market.model_validate_json(market.model_dump_json())
    account = rc1_targets.Account.model_validate_json(account.model_dump_json())
    marks = {sid: Mark.model_validate(value) for sid, value in marks.items()}
    _require(isinstance(lineage, str) and re.fullmatch("[0-9a-f]{64}", lineage)
             and account.account == expected_account and account.account.int
             and account.fractional_history is None and account.cash_review is None)
    testudo_execution._power(account, multiplier, buying_power)
    with localcontext() as ctx:
        ctx.prec = 64
        testudo_execution._validate_book(prior, reading.next_open, market, marks, account, shadow_nav, max_episodes=True)
        terms = _terms(prior, account, marks, shadow_nav, prior_exposure, target)
    evidence = dict(reading=asdict(reading) | dict(session=str(reading.session), next_open=str(reading.next_open)),
                    portfolio=prior.model_dump(mode="json"), market=market.model_dump(mode="json"),
                    marks={sid: m.model_dump(mode="json") for sid, m in marks.items()},
                    prior=None if prior_exposure is None else decimal_text(prior_exposure),
                    nav=str(shadow_nav), multiplier=str(multiplier), power=str(buying_power), lineage=lineage,
                    account=account.model_dump(mode="json"))
    key = sha256(b"aegis-max-preview/1\0" + canonical_json(evidence)).hexdigest()
    result = Preview(canonical_json(dict(aegis_max=key, lineage=lineage, session=str(account.session),
                                         exposure=decimal_text(target), account=evidence["account"], **terms)))
    _require(result.plan.target_session == account.session)
    return result


def funding(preview: Preview, *, expected_digest: str, account: rc1_targets.Account,
            multiplier: Decimal, buying_power: Decimal) -> OpeningPlan:
    """Recompute remaining purchases from verified post-sale balances. Never submit."""
    _require(type(preview) is Preview)
    return testudo_execution.funding(preview, expected_digest=expected_digest, account=account,
                                    multiplier=multiplier, buying_power=buying_power)
