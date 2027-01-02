"""Synthetic dividend evidence, independent of any trading or storage path."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D, ROUND_UP, localcontext
from uuid import UUID

import pytest

from aegis_ira import income as inc
from stocker_batch import aegis_payments as pay, v3_broker


ACCOUNT, ASSET, ACTION, OTHER = (UUID(int=n) for n in range(1, 5))
EX, DUE, SAT, SUN, LATE = (date(2027, 1, n) for n in range(7, 12))
FIRST = datetime(2027, 1, 11, 21, 1, tzinfo=UTC)
SECOND = FIRST + timedelta(seconds=1)
LOT = inc.Holding(ASSET, "BIL", D("3.125"))
TERM = pay.Dividend(symbol="BIL", asset=ASSET, action=ACTION, session=str(EX), payable=str(DUE),
                    rate="0.64", fingerprint="a"*64)


def _row(day, key, code, amount):
    return dict(id="activity::" + key, activity_type=code, account_id=str(ACCOUNT), asset_id=str(ASSET),
                symbol="BIL", corporate_action_id=str(ACTION), net_amount=amount, status="executed",
                date=str(day), currency="USD", created_at=f"{day}T14:00:00.000000001Z")


GROSS = dict(_row(DUE, "gross", "DIV", "2.00"), qty="3.125")
TAX = _row(LATE, "tax", "DIVFT", "-0.50")


def _case(gross=(GROSS,), later=(TAX,), *, term=TERM, paid="42", final="41.50", through=LATE):
    # Three XNYS sessions, but both histories also cover the two non-session days.
    days = (inc.Day(EX, (LOT,), (term,), D(40), D(40)),
            inc.Day(DUE, (), (), D(40), D(paid)),
            inc.Day(LATE, (), (), D(paid), D(final)))
    posts = {DUE: gross, LATE: later}
    pages = tuple(inc.Page(day, deepcopy(list(posts.get(day, ())))) for day in (EX, DUE, SAT, SUN, LATE)
                  if day <= through)
    return dict(account=ACCOUNT, inception=EX, through=through, days=tuple(d for d in days if d.session <= through),
                first=inc.Observation(ACCOUNT, FIRST, pages), second=inc.Observation(ACCOUNT, SECOND, deepcopy(pages)),
                now=SECOND)


def _deny(**args):
    with pytest.raises(ValueError, match="^Unverified Roth income$") as error:
        inc.compare(**args)
    assert error.value.__cause__ is error.value.__context__ is None
    assert inc.summary(**args) is None


def _change(args, i, **updates):
    days = list(args["days"])
    days[i] = replace(days[i], **updates)
    return dict(args, days=tuple(days))


def test_pre_sale_fractional_holding_survives_disposal_and_late_debit_replays_the_original_receipt():
    args = _case()
    with localcontext() as ctx:
        ctx.prec = 3
        proof = inc.compare(**args)
    assert not proof.rights and proof.account == ACCOUNT and proof.through == LATE
    (paid, gross), (taxed, tax) = proof.receipts
    assert (paid, taxed) == (DUE, LATE) and gross.amount == D("2") and tax.amount == D("-.5")
    assert gross.max_asset == tax.max_asset == ASSET and gross.claim == tax.claim
    assert tax.max_gross.identifier == GROSS["id"] and tax.max_gross.posted == DUE
    assert tax.max_gross.reference == gross.reference == v3_broker.capture(DUE, [GROSS])[0].fingerprint
    assert inc.summary(**args) == {"outstanding": 0, "earliest_payable": None}
    assert "BIL" not in repr(proof) and str(ACCOUNT) not in repr(proof)


@pytest.mark.parametrize("shares,rate,expected,wrong", [
    ("3.125", "0.31", "0.96", "0.97"),
    ("3.125", "0.319999999999999999999", "0.99", "1.00"),
    ("3.000000000", "0.325", "0.98", "0.97"),
    ("3", "0.315", "0.94", "0.95"),
])
def test_only_the_aggregate_roth_dividend_matches_even_with_consistent_cash(shares, rate, expected, wrong):
    term = TERM.model_copy(update=dict(rate=D(rate)))
    held = (replace(LOT, quantity=D(shares)),)

    def trial(amount):
        rows = () if amount is None else (dict(GROSS, qty=shares, net_amount=amount),)
        paid = str(D(40) + D(amount or "0"))
        return _change(_case(rows, (), term=term, paid=paid, through=DUE), 0, held=held)

    unpaid, paid, mismatch = trial(None), trial(expected), trial(wrong)
    with localcontext() as ctx:
        ctx.prec, ctx.rounding = 2, ROUND_UP
        right, = inc.compare(**unpaid).rights
        assert isinstance(right, pay.Right) and right.gross == D(expected)
        proof = inc.compare(**paid)
        assert not proof.rights
        (_, credit), = proof.receipts
        assert credit.claim.gross == credit.amount == D(expected)
        _deny(**mismatch)


def test_fractional_subcent_right_expires_after_due_date_without_credit():
    term = TERM.model_copy(update=dict(rate=D("0.003")))  # 3.125 shares earn $0.009375.
    due = _case((), (), term=term, paid="40", through=DUE)
    right, = inc.compare(**due).rights
    assert (right.shares, right.rate, right.gross) == (LOT.quantity, term.rate, D("0.00"))
    assert not inc.compare(**_case((), (), term=term, paid="40", final="40")).rights
    _deny(**_case((dict(GROSS, net_amount="0.01"),), (), term=term, paid="40.01", through=DUE))


def test_unpaid_and_zero_cent_rights_retain_terms_but_never_add_cash():
    tiny = TERM.model_copy(update=dict(rate=D("0.001")))
    zero = tiny.model_copy(update=dict(asset=UUID(int=5), symbol="MSFT", action=OTHER, fingerprint="b"*64))
    lots = (LOT, inc.Holding(zero.asset, zero.symbol, LOT.quantity))
    for end, count in ((DUE, 2), (LATE, 1)):
        args = _change(_case((), (), paid="40", final="40", through=end), 0, held=lots, terms=(TERM, zero))
        rights = inc.compare(**args).rights
        assert len(rights) == count and rights[0].gross == D("2.00")
        assert all(r.shares == LOT.quantity for r in rights)
        assert inc.summary(**args) == dict(outstanding=count, earliest_payable=str(DUE))
    _deny(**_case((dict(GROSS, net_amount="0"),), (), term=tiny, paid="40", final="40"))
    _deny(**_case((), (), paid="42", final="42"))


def test_prior_tax_cannot_consume_the_new_right_for_the_same_asset():
    today = TERM.model_copy(update=dict(session=LATE, payable=LATE + timedelta(days=1),
                                        action=OTHER, fingerprint="b"*64))
    args = _change(_case(), 2, held=(LOT,), terms=(today,))
    proof = inc.compare(**args)
    assert proof.rights[0].action == OTHER and proof.receipts[-1][1].claim.action == ACTION
    _deny(**_change(args, 2, terms=(today.model_copy(update=dict(action=ACTION)),)))
    _deny(**_change(args, 2, terms=(today.model_copy(update=dict(fingerprint=TERM.fingerprint)),)))
    _deny(**_change(args, 2, terms=(today.model_copy(update=dict(action=ACTION, rate=D("1.01"))),)))


@pytest.mark.parametrize("selected", [ACTION, OTHER])
def test_two_equal_gross_payments_one_tax_after_disposal_and_quiet_session(selected):
    # Both gross receipts have the same ticker, asset, amount and quantity.
    # Only the corporate action ID can tell which earlier gross was taxed.
    quiet, debit = date(2027, 1, 12), date(2027, 1, 13)
    next_term = TERM.model_copy(update=dict(session=DUE, payable=LATE, action=OTHER, fingerprint="b"*64))
    gross2 = dict(_row(LATE, "second", "DIV", "2.00"), qty="3.125", corporate_action_id=str(OTHER))
    args = _change(_case(later=(gross2,), final="44"), 1, held=(LOT,), terms=(next_term,))
    now = datetime(2027, 1, 13, 21, 1, tzinfo=UTC)
    tax = dict(_row(debit, "later", "DIVFT", "-0.50"), corporate_action_id=str(selected))
    args.update(through=debit, now=now, days=args["days"] + (
        inc.Day(quiet, (), (), D(44), D(44)), inc.Day(debit, (), (), D(44), D("43.50"))))
    for name, seconds in (("first", 1), ("second", 0)):
        pages = args[name].pages + (inc.Page(quiet, []), inc.Page(debit, [dict(tax)]))
        args[name] = inc.Observation(ACCOUNT, now - timedelta(seconds=seconds), pages)
    earlier, newer, withheld = (row for _, row in inc.compare(**args).receipts)
    paid = earlier if selected == ACTION else newer
    assert withheld.max_gross.identifier == paid.identifier
    assert withheld.max_gross.reference == paid.reference
    assert withheld.max_gross.posted == (DUE if selected == ACTION else LATE)
    for name in ("first", "second"):
        del args[name].pages[-1].rows[0]["corporate_action_id"]
    _deny(**args)


def test_net_zero_still_requires_the_exact_pair_and_the_observed_balances_on_each_day():
    full = dict(_row(DUE, "tax", "DIVNRA", "-2"), created_at="2027-01-08T14:00:00.000000002Z")
    args = _case((GROSS, full), (), paid="40", final="40")
    args["second"].pages[1].rows.reverse()
    assert len(inc.compare(**args).receipts) == 2
    _deny(**_case((full,), (), paid="38", final="38"))
    _deny(**_case((GROSS, dict(full, net_amount="-2.01")), (), paid="39.99", final="39.99"))
    _deny(**_case((GROSS, full), (TAX,), paid="40", final="39.50"))
    _deny(**_case(paid="41.99"))
    _deny(**_case(final="41.49"))
    _deny(**_change(_case(final="40.50"), 2, before=D(41)))
    _deny(**_change(_case(), 0, before=D(-1), after=D(-1)))


def test_unproven_duplicate_events_and_same_day_ex_pay_are_rejected():
    duplicate = TERM.model_copy(update=dict(action=OTHER, fingerprint="b"*64))
    credit = dict(GROSS, corporate_action_id=str(OTHER), id="activity::extra")
    args = _case((GROSS, credit), (), paid="44", final="44")
    _deny(**_change(args, 0, terms=(TERM, duplicate)))
    _deny(**_case(term=TERM.model_copy(update=dict(payable=EX))))


def test_matching_cash_cannot_legitimize_a_wrong_gross_or_a_missing_entitlement():
    _deny(**_case((dict(GROSS, net_amount="2.01"),), (), paid="42.01", final="42.01"))
    _deny(**_case((dict(GROSS, net_amount="2.001"),), (), paid="42", final="42"))
    for field in ("action", "payable", "rate"):
        partial = TERM.model_copy(update={field: None})
        args = _case((), (), term=partial, paid="40", final="40")
        _deny(**args)
        assert not inc.compare(**_change(args, 0, held=())).rights


@pytest.mark.parametrize("opening", [D(0), D(40)])
def test_debits_require_the_earlier_credit_to_the_exact_nanosecond(opening):
    def trial(debit):
        args = _case((debit, GROSS), (), paid=str(opening), through=DUE)
        args = _change(args, 0, before=opening, after=opening)
        return _change(args, 1, before=opening)

    debit = _row(DUE, "first", "DIVFT", "-2")
    later = dict(debit, created_at="2027-01-08T14:00:00.000000002Z")
    assert len(inc.compare(**trial(later)).receipts) == 2
    _deny(**trial(dict(debit, created_at="2027-01-08T14:00:00.000000000Z")))
    _deny(**trial(debit))
    _deny(**trial({k: v for k, v in debit.items() if k != "created_at"}))


def test_tax_component_is_single_use_across_codes_and_history():
    another = dict(TAX, id="activity::again", activity_type="DIVNRA")
    _deny(**_case(later=(TAX, another), final="41"))
    initial = dict(_row(DUE, "one", "DIVFT", "-0.50"), created_at="2027-01-08T15:00:00Z")
    _deny(**_case((GROSS, initial), (another,), paid="41.50", final="41"))
    _deny(**_case((), (TAX,), paid="40", final="39.5"))
    _deny(**_case((GROSS, dict(GROSS, id="activity::other")), (), paid="44", final="44"))
    _deny(**_case(later=(dict(TAX, id=GROSS["id"]),)))
    _deny(**_case(), reserved=(GROSS["id"],))
    _deny(**_case(), reserved=(TAX["id"],))
    _deny(**_case(), reserved=("::" + "x"*79,))


@pytest.mark.parametrize("change", [
    {"status": "pending"}, {"currency": "CAD"}, {"account_id": str(OTHER)}, {"asset_id": str(OTHER)},
    {"symbol": "BILX"}, {"corporate_action_id": str(OTHER)}, {"date": str(EX)}, {"qty": "1"},
    {"activity_type": "ACAT"}, {"activity_type": "FEE"}, {"order_id": str(OTHER)}, {"transfer": "yes"},
    {"net_amount": "NaN"}, {"net_amount": "Infinity"}, {"net_amount": "2e0"}, {"net_amount": 2.0},
    {"created_at": "bad"}, {"created_at": "2027-01-08T12:00:00"}, {"created_at": "2027-01-12T14:00:00Z"},
])
def test_contradictory_or_mixed_activities_rejected_in_both_reads(change):
    _deny(**_case((dict(GROSS, **change),)))
    _deny(**_case(later=(dict(TAX, **change),)))


@pytest.mark.parametrize("field", ["id", "account_id", "status", "date", "currency", "asset_id",
                                   "symbol", "corporate_action_id", "net_amount"])
def test_explicit_identifiers_and_terms_required_even_for_a_unique_candidate(field):
    _deny(**_case(({k: v for k, v in GROSS.items() if k != field},)))
    _deny(**_case(later=({k: v for k, v in TAX.items() if k != field},)))


def test_old_gross_must_be_independently_recaptured_even_when_the_amount_still_matches():
    for change in ([], [dict(GROSS, net_amount="2")], [dict(GROSS, id="activity::new")]):
        args = _case()
        args["second"].pages[1].rows[:] = change
        _deny(**args)
    args = _case()
    args["second"].pages[1].rows[0] = args["first"].pages[1].rows[0]
    _deny(**args)
    args = _case()
    _deny(**dict(args, second=replace(args["first"], observed=SECOND)))


def test_explicit_opening_and_calendar_coverage_no_weekend_cash():
    args = _case()
    first = args["first"]
    _deny(**dict(args, first=replace(first, pages=first.pages[:2] + first.pages[3:])))
    _deny(**dict(args, days=args["days"][1:]))
    _deny(**dict(args, days=args["days"][::2]))
    _deny(**dict(args, days=args["days"][::-1]))
    _deny(**dict(args, through=SUN))
    _deny(**dict(args, inception=SAT))
    for name in ("first", "second"):
        args[name].pages[2].rows.append(_row(SAT, "other", "DIV", "2"))
    _deny(**args)


def test_observation_identity_sequence_and_time_bounds():
    args = _case()
    _deny(**dict(args, second=replace(args["second"], pages=args["first"].pages)))
    shared_row = _case()
    shared_row["second"].pages[1].rows[0] = shared_row["first"].pages[1].rows[0]
    _deny(**shared_row)
    for stamp in (FIRST.replace(tzinfo=None), FIRST - timedelta(minutes=2), SECOND):
        _deny(**dict(args, first=replace(args["first"], observed=stamp)))
    _deny(**dict(args, now=FIRST))
    _deny(**dict(args, second=replace(args["second"], account=OTHER)))
    _deny(**_case(later=(dict(TAX, created_at="2027-01-11T21:01:00.000000001Z"),)))
    assert inc.summary() is None


def test_pre_sale_identity_missing_terms_and_bad_decimals_never_earn():
    _deny(**_change(_case(), 0, held=()))
    _deny(**_change(_case(), 0, held=(LOT, LOT)))
    for edit in (dict(symbol="ALT"), dict(asset=OTHER), dict(session=DUE), dict(payable=LATE),
                 dict(payable=None), dict(action=None), dict(rate=None), dict(rate=D("Infinity"))):
        _deny(**_case(term=TERM.model_copy(update=edit)))
    for amount in (D("NaN"), D("-Infinity"), D("1E+9999999"), D("0.00000000001"), 1.0):
        _deny(**_change(_case(), 0, held=(replace(LOT, quantity=amount),)))
        _deny(**_change(_case(), 0, before=amount))
