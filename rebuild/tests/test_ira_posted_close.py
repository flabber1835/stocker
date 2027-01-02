"""Reconcile independently posted charges and income against two simulated journals."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
from uuid import UUID

import pytest

from aegis_ira import execution as ex, income as inc, posted_close as pc
from stocker_batch import aegis_payments as pay
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
from test_ira_daily_fees import statement as make_statement
from test_ira_paired_dispatch import midday_transfers, paired
from test_ira_paired_recovery import _check_false_statement, _pin, run
from test_ira_reentry_reads import _body


def _terms(r, *rows):
    return pc.Terms(r.plan.opening, r.plan.lineage, rows)


def _compare(x, args):
    return pc.compare(x.db, x.cold, x.binding, x.source, **args)


def _evidence(r, x, terms, payments):
    day = r.plan.opening
    calendar = closing_calendar(r.plan.close)
    close = calendar.session_close(day).to_pydatetime()
    statement = make_statement(r.plan, r.charges, close + timedelta(minutes=1))
    debits = tuple(d.model_copy(update={"key": d.key.replace("/", "::")}) for d in statement.debits)
    statement = statement.model_copy(update={"debits": debits})
    fees = [dict(id=d.key, activity_type=d.kind, activity_sub_type=d.subtype, net_amount=str(d.net),
                 currency=d.currency, status=d.status, date=str(day), created_at=d.created.isoformat())
            for d in debits]
    pages = tuple(inc.Page(t.opening, deepcopy(list(payments)) if t.opening == day else []) for t in terms)
    first = inc.Observation(r.binding.account, close + timedelta(minutes=2), pages)
    second = inc.Observation(r.binding.account, first.observed + timedelta(seconds=1), deepcopy(pages))
    pair = r.pair(start=close + timedelta(minutes=3))
    pair.clock.body.update(is_open=False, next_close=calendar.session_close(calendar.next_session(day)).isoformat())
    credit = sum((D(row["net_amount"]) for row in payments), D(0))
    for batch in pair.first, pair.second:
        account = _body(batch, "account")
        account["accrued_fees"] = "0.00"
        # Execution has already deducted each fee from these balances.
        for key in ("cash", "buying_power", "equity"):
            account[key] = str(D(account[key]) + credit)
        _body(batch, "activities").rows.extend(deepcopy([*fees, *payments]))
    return dict(terms=terms, expected=pc.digest(x.source.expected, terms), statement=statement,
                first=first, second=second, pair=pair)


@contextmanager
def _bundle(r, terms, payments=()):
    calls = r.calls.copy()
    with _pin(r) as x:
        original = ex.capture(x.db, x.binding)
        assert ex.capture(x.cold, x.binding) == original
        yield x, _evidence(r, x, terms, payments)
        assert ex.capture(x.db, x.binding) == ex.capture(x.cold, x.binding) == original
        assert r.stores["pins"].latest() == x.source.expected
        assert r.calls == calls


@pytest.fixture
def posted(paired):
    r = paired
    r.load(0, ("0",))
    r.stage("buy", 1)
    assert r.cash == r.power == D(".99") and r.charges["CAT"] == D(".01")
    with _bundle(r, (_terms(r),)) as case:
        yield case


@pytest.fixture
def sold(paired):
    r = paired
    targets = ("0", "1", "1")
    r.load(0, targets)
    r.stage("buy", 1)
    first = _terms(r)
    r.load(1, targets)
    term = pay.Dividend(symbol="BIL", asset=r.bill, action=UUID(int=8801), session=str(r.plan.opening),
                        payable=str(r.plan.opening + timedelta(days=1)), rate="0.1", fingerprint="9"*64)
    second = _terms(r, term)
    sale, = r.stage("sell", 1)
    assert sale.symbol == "BIL" and sale.size == D("1249.99")
    r.stage("buy", 20)
    r.load(2, targets)
    r.now = r.earliest
    assert r.stage("idle", 0) == () and "BIL" not in r.positions
    payment = dict(id="income::one", activity_type="DIV", account_id=str(r.binding.account),
                   asset_id=str(term.asset), symbol=term.symbol, corporate_action_id=str(term.action),
                   net_amount="124.99", qty="1249.99", status="executed", date=str(r.plan.opening),
                   currency="USD", created_at=(r.now + timedelta(hours=1)).isoformat())
    with _bundle(r, (first, second, _terms(r)), (payment,)) as case:
        yield case


def _assert_receipt(x, args, amount, count):
    result = _compare(x, args)
    assert result is not None
    assert result.anchor == x.source.expected.digest and result.projection == args["expected"]
    assert result.statement_hash == sha256(canonical_json(args["statement"].model_dump(mode="json"))).hexdigest()
    assert (result.credited, result.payments, result.outstanding) == (D(amount), count, 0)
    assert str(x.binding.account) not in repr(result)


def test_posted_fee_needs_exact_fill_charge_and_account_evidence(posted):
    x, args = posted
    _assert_receipt(x, args, "0", 0)
    assert pc.compare(x.cold, x.db, x.binding, x.source, **args) is None
    assert pc.compare(x.db, x.db, x.binding, x.source, **args) is None
    stale = x.source.expected.model_copy(update={"digest": "0" * 64})
    assert pc.compare(x.db, x.cold, x.binding, replace(x.source, expected=stale), **args) is None
    moved = deepcopy(args)
    midday_transfers(moved["pair"], x.plan.opening)
    assert _compare(x, moved) is None
    assert _compare(x, dict(args, statement=args["statement"].model_copy(update={"complete": False}))) is None
    for fault in ("accrual", "missing", "duplicate", "subtype", "fill", "transfer", "double_debit"):
        bad = deepcopy(args)
        for batch in bad["pair"].first, bad["pair"].second:
            account, rows = _body(batch, "account"), _body(batch, "activities").rows
            if fault == "accrual":
                account["accrued_fees"] = "0.01"
            elif fault == "missing":
                rows.pop()
            elif fault == "duplicate":
                rows.append(rows[-1].copy())
            elif fault == "subtype":
                rows[-1]["activity_sub_type"] = "SEC"
            elif fault == "fill":
                rows.pop(0)
            elif fault == "transfer":
                account.pop("pending_transfer_out")
            else:
                for key in ("cash", "buying_power", "equity"):
                    account[key] = str(D(account[key]) - D(".01"))
        assert _compare(x, bad) is None, fault


def test_ex_date_sale_preserves_the_fractional_right_on_a_later_idle_close(sold):
    x, args = sold
    assert not args["statement"].debits
    _assert_receipt(x, args, "124.99", 1)
    start, ex_date, end = args["terms"]
    expired = f"{start.opening}::CAT"
    original = deepcopy(x.pair)
    assert run(x, restored=True) == "matched_held"
    for batch in original.first, original.second:
        rows = _body(batch, "activities").rows
        assert all(row["id"] != expired for row in rows)
        next(row for row in rows if row["activity_type"] == "FILL")["id"] = expired
    assert run(x, restored=True, read=lambda: original) == "held"
    term, = ex_date.rows
    altered = replace(ex_date, rows=(term.model_copy(update={"fingerprint": "8"*64}),))
    assert _compare(x, dict(args, terms=(start, altered, end))) is None
    for fault in ("early", "rounded_up", "prior_fee", "missing", "different", "alias", "power",
                  "reuse_fill", "reuse_payment", "duplicate_action", "changed_row"):
        bad = deepcopy(args)
        independent = [bad[key].pages[-1].rows[0] for key in ("first", "second")]
        for batch in bad["pair"].first, bad["pair"].second:
            account, rows = _body(batch, "account"), _body(batch, "activities").rows
            if fault == "early":
                for row in (*independent, rows[-1]):
                    row["created_at"] = f"{end.opening}T14:30:00Z"
            elif fault == "rounded_up":
                for row in (*independent, rows[-1]):
                    row["net_amount"] = "125.00"
                for key in ("cash", "buying_power", "equity"):
                    account[key] = str(D(account[key]) + D(".01"))
            elif fault == "prior_fee":
                rows.remove(next(row for row in rows if row.get("activity_sub_type") == "SEC"))
            elif fault == "missing":
                rows.pop()
            elif fault == "different":
                rows[-1]["id"] = "income::other"
            elif fault == "alias":
                bad["first"].pages[-1].rows[0] = rows[-1]
            elif fault == "reuse_fill":
                next(row for row in rows if row["activity_type"] == "FILL")["id"] = expired
            elif fault == "reuse_payment":
                for row in (*independent, rows[-1]):
                    row["id"] = expired
            elif fault == "duplicate_action":
                rows.append(dict(rows[-1], id="income::twice"))
                for key in ("cash", "buying_power", "equity"):
                    account[key] = str(D(account[key]) + D("124.99"))
            elif fault == "changed_row":
                rows[-1]["qty"] = "0"
            else:
                account["buying_power"] = str(D(account["buying_power"]) - D(".01"))
        if fault == "duplicate_action":
            for key in ("first", "second"):
                rows = bad[key].pages[-1].rows
                rows.append(dict(rows[-1], id="income::twice"))
        assert _compare(x, bad) is None, fault


def test_confirmed_sales_cannot_close_a_rotation_before_its_purchase_leg(paired):
    r = paired
    targets = ("0", "1")
    r.load(0, targets)
    r.stage("buy", 1)
    first = _terms(r)
    r.load(1, targets)
    r.stage("sell", 1)
    terms = (first, _terms(r))
    with _bundle(r, terms) as (x, args):
        assert _compare(x, args) is None
    r.stage("buy", 20)
    with _bundle(r, terms) as (x, args):
        _assert_receipt(x, args, "0", 0)


def test_unmatchable_paired_fee_id_cannot_seal_a_claim(paired):
    r = paired
    r.load(0, ("0",))
    r.stage("buy", 1)
    r.load(1, ("0", "0"))
    r.now = r.earliest
    good = r.statement
    debit, = good.debits
    bad = debit.model_copy(update={"key": "2027-01-04/CAT"})
    r.statement = good.model_copy(update={"debits": (bad,)})
    original = ex.capture(r.db, r.binding)
    calls = r.calls.copy()
    with pytest.raises(ValueError):
        r.claim()
    assert ex.capture(r.db, r.binding) == original and r.calls == calls
    r.statement = good
    assert r.stage("idle", 0) == () and r.calls == calls
    with _pin(r) as x:
        original = ex.capture(x.cold, x.binding)
        _check_false_statement(x, r.statement.model_copy(update={"debits": (bad,)}).model_dump(mode="json"),
                               idle=True)
        assert ex.capture(x.cold, x.binding) == original


def test_idle_close_requires_an_empty_statement_and_respects_matching_manual_holds(paired):
    r = paired
    targets = ("0", "0")
    r.load(0, targets)
    r.stage("buy", 1)
    first = _terms(r)
    r.load(1, targets)
    r.now = r.earliest
    assert r.stage("idle", 0) == ()
    terms = (first, _terms(r))
    with _bundle(r, terms) as (x, args):
        assert args["statement"].complete and not args["statement"].debits
        _assert_receipt(x, args, "0", 0)
        assert _compare(x, dict(args, statement=None)) is None
    ex.halt(r.db, r.binding)
    with _bundle(r, terms) as (x, args):
        assert _compare(x, args) is None
        assert ex.halted(x.db, x.binding) == ex.halted(x.cold, x.binding) == "manual"
