from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_auto_review as auto, rc1_evidence, rc1_prices, rc1_rehearsal
from stocker_batch import rc1_daily, rc1_restart
from stocker_batch.alpaca_data import DATA_ORIGIN, PAPER_ORIGIN, action_window
from stocker_batch.planning import PlanningRefused
from test_figi import asset
from test_rc1_restart import counts, recover, sealed
from test_v3_feed import CASH, DAY, feed, listing


def _bar(value):
    return dict(o=D(value), h=D(value), l=D(value), c=D(value), v=D("1000000"))


@pytest.fixture
def ready(sealed):
    return review_source(sealed, through=sealed.days[-2])


def review_source(r, *, through):
    records = {}
    for index, row in enumerate(r.directory.values()):
        row["cusip"] = next(c for i in range(10) if rc1_evidence.valid_cusip(c := f"{index+1:08d}{i}"))
        records["/v2/assets/" + row["cusip"]] = asset(row["ticker"], UUID(row["asset_id"]).int)
    for day in r.days[:-1]:
        listings = {sid: dict(value, session=str(day)) for sid, value in r.directory.items()}
        (r.root / "reviews" / f"{day}.json").write_text(json.dumps(dict(r.review, listings=listings, session=str(day))))
    r.path = r.root / "reviews" / f"{r.day}.json"
    r.path.unlink()
    assert recover(r, True, through=through)["status"] == "ready"
    r.source = feed()

    def read(origin, path, params):
        if origin == PAPER_ORIGIN:
            assert not params
            return records[path]
        assert origin == DATA_ORIGIN and path == rc1_actions.PATH
        first, last = action_window(r.day, r.day)
        assert params == dict(symbols=",".join(sorted(row["ticker"] for row in r.directory.values())),
                              start=str(first), end=str(last), data_quality="all", limit=1000)
        return dict(corporate_actions={}, next_page_token=None)

    r.source._get_json.side_effect = read
    r.source.historical_rows = Mock(side_effect=lambda symbols, days, adjustment, close: {
        t: {day: _bar(400) for day in days} for t in symbols})
    r.publish = lambda **kw: auto.publish(r.db, r.root, r.day, r.account, **(
        dict(clock=r.now, source_factory=lambda: r.source) | kw))
    return r


def test_moved_completed_review_requires_identical_saved_evidence(ready):
    import shutil

    r = ready
    original = r.root
    r.root = original.with_name("relocated")
    shutil.copytree(original, r.root)
    prior = r.root / "reviews" / f"{r.days[-2]}.json"
    saved = prior.read_bytes()
    prior.write_text(json.dumps(dict(json.loads(saved), reference="altered")))
    with pytest.raises(PlanningRefused):
        r.publish(source_factory=Mock(side_effect=AssertionError))
    prior.write_bytes(saved)
    assert r.publish() == "published"
    assert not r.path.exists()


@pytest.mark.parametrize("fault", ["reference", "listing", "stamp", "settlement"])
def test_receipt_alone_cannot_authorize_changed_review(ready, fault):
    r = ready
    assert r.publish() == "published"
    fields = json.loads(r.path.read_bytes())
    ref = fields["reference"]
    if fault == "reference":
        fields["reference"] = ref[:-1] + ("a" if ref[-1] != "a" else "b")
    elif fault == "stamp":
        fields["reference"] = "auto:1000000000:" + ref.split(":")[-1]
    elif fault == "listing":
        next(iter(fields["listings"].values()))["cusip"] = "037833100"
    else:
        fields["settlement"] = {"postings": [dict(status="posted", activity_id="test", action_id=str(UUID(int=32)),
                                                   account=str(r.account), security_id="A", session=str(r.day),
                                                   amount="5", balance="5")]}
    r.path.write_text(json.dumps(fields))
    with pytest.raises(PlanningRefused):
        r.publish(source_factory=Mock(side_effect=AssertionError))
    initial = counts(r)
    assert recover(r, True)["status"] == "blocked" and counts(r) == initial


@pytest.mark.parametrize("mismatch", [0, 1])
def test_split_basis_difference_on_either_day_requires_review(mismatch):
    days = [DAY - timedelta(days=1), DAY]
    observations = []
    for index, day in enumerate(days):
        value = 200 if mismatch == index else 400
        quote = rc1_prices.Quotes(raw_open="400", signal_open=str(value), bars=[
            dict(session=str(day), raw_close="400", signal_close=float(value), volume=1000000.)])
        observations.append(rc1_prices.Prices((day,), {"XY": quote}, {}))
    source = Mock()
    source.historical_rows.return_value = {"XY": {day: _bar(400) for day in days}}
    with pytest.raises(PlanningRefused):
        auto._prices(source, {"id": listing()}, {}, *observations)


def _sealed(day, volume=1000000.):
    quote = rc1_prices.Quotes(raw_open="400", signal_open="400", bars=[
        dict(session=str(day), raw_close="400", signal_close=400., volume=volume)])
    return rc1_prices.Prices((day,), {"XY": quote}, {})


def test_review_binds_later_volume_but_preserves_both_sealed_inputs():
    days = [DAY - timedelta(days=1), DAY]
    sealed = [_sealed(day) for day in days]
    raw = {d: _bar(400) for d in days}

    def check(adjusted):
        source = Mock()
        source.historical_rows.side_effect = [{"XY": raw}, {"XY": adjusted}]
        return auto._prices(source, {"id": listing()}, {}, *sealed)

    digest = check(raw)
    for d in days:
        raw[d]["v"] += 103
        updated = check(raw)
        assert updated != digest
        digest = updated
        assert all(p.equities["XY"].bars[-1].volume == 1000000 for p in sealed)
        with pytest.raises(PlanningRefused):
            check(raw | {d: dict(raw[d], v=raw[d]["v"] + 1)})


@pytest.mark.parametrize("sealed,latest", [
    (None, D(10)), (0., D(10)), (10., D(9)), (10., D("9.99999999999999999")),
    (10., D("10.5")), (10.5, D(11)), (10., D(2**53 + 1)), (10., D("NaN")), (10., D("Infinity")),
])
def test_invalid_later_volume_blocks_even_when_both_responses_agree(sealed, latest):
    bar = dict(_bar(400), v=latest)
    with pytest.raises(PlanningRefused):
        auto.rc1_pending_prices.scale(_sealed(DAY, sealed), "XY", DAY, bar, bar)


@pytest.mark.parametrize("field", ["o", "c"])
def test_later_volume_cannot_hide_a_price_revision(field):
    bar = dict(_bar(400), v=D(1000001), h=D(401))
    bar[field] = D(401)
    with pytest.raises(PlanningRefused):
        auto.rc1_pending_prices.scale(_sealed(DAY), "XY", DAY, bar, bar)


def test_quiet_day_replays_once_without_touching_original_or_rechecking_network(ready):
    r = ready
    files = {p: p.read_bytes() for p in r.root.rglob("*") if p.is_file()}
    before = counts(r)
    assert r.publish() == "published"
    assert counts(r) == before and all(p.read_bytes() == data for p, data in files.items())
    review, settlement = rc1_rehearsal.read_review(r.path)
    assert review.model_dump(mode="json") == dict(r.review, reference=review.reference)
    assert review.reference.startswith("auto:") and settlement == rc1_rehearsal.Settlement()
    assert r.source._get_json.call_count == len(r.directory) + 1
    assert [call.args[2] for call in r.source.historical_rows.call_args_list] == ["raw", "dividend"]
    assert r.path.stat().st_mode & 0o777 == 0o600
    assert recover(r, True)["replayed"] == 1
    assert r.publish(source_factory=Mock(side_effect=AssertionError)) == "existing"


def test_retry_checks_live_receipt_before_and_after_automatic_publication(ready):
    r = ready
    path = rc1_daily.receipt_path(r.root, r.day)
    original = rc1_daily.Receipt.model_validate_json(path.read_bytes())

    def retry(delta):
        data = original.model_copy(update={"captured_at": r.now() + timedelta(seconds=delta)}).encode()
        path.write_bytes(data)
        result = rc1_daily.run(r.dsn, r.root, r.day, r.now(), account=r.account, clock=r.now, verify_only=True)
        assert path.read_bytes() == data
        return result["status"]

    assert retry(1) == "blocked"
    assert retry(0) == "captured"
    assert r.publish() == "published"
    assert retry(-1) == "blocked"
    assert retry(0) == "captured"
    assert recover(r, True)["replayed"] == 1
    r.path.unlink()  # Require the journal seal independently of the review file.
    assert retry(-1) == "blocked"
    assert retry(0) == "captured"


def test_existing_and_competing_reviews_are_preserved_even_when_unresolved(ready):
    r = ready
    manual = json.dumps(r.review)

    def compete():
        r.path.write_text(manual)
        return r.source

    assert r.publish(source_factory=compete) == "existing"
    assert r.path.read_text() == manual
    unresolved = json.dumps(dict(r.review, unresolved=["warrants"]))
    r.path.write_text(unresolved)
    with pytest.raises(PlanningRefused):
        r.publish(source_factory=Mock(side_effect=AssertionError))
    assert r.path.read_text() == unresolved


def test_reject_wrong_day_missing_capture_or_prior_pin_before_provider(ready):
    r = ready
    blocked = Mock(side_effect=AssertionError)
    for delta in (timedelta(minutes=-1), timedelta(days=1)):
        with pytest.raises(PlanningRefused):
            r.publish(source_factory=blocked, clock=lambda: r.now() + delta)
    path = r.root / "reviews" / f"{r.days[-2]}.json"
    path.write_text(json.dumps(dict(json.loads(path.read_bytes()), reference="amended")))
    with pytest.raises(PlanningRefused):
        r.publish(source_factory=blocked)
    (r.root / "daily" / f"{r.day}.json").unlink()
    with pytest.raises(PlanningRefused) as refused:
        r.publish(source_factory=blocked)
    assert refused.value.reason == "RC1_DISTRIBUTION_REVIEW_REQUIRED" and not r.path.exists()


def test_block_unconfirmed_identity_or_price_and_recheck_seal_after_read(ready):
    r = ready
    read = r.source._get_json.side_effect
    for change in (dict(status="inactive"), dict(error="partial"), dict(errors=[])):
        def respond(origin, *args, extra=change):
            record = read(origin, *args)
            return record | extra if origin == PAPER_ORIGIN else record

        r.source._get_json.side_effect = respond
        with pytest.raises(PlanningRefused):
            r.publish()
        assert not r.path.exists()
    r.source._get_json.side_effect = read
    bars = r.source.historical_rows.side_effect
    r.source.historical_rows.side_effect = lambda s, d, a, c: bars(s, d, a, c) if a == "raw" else {
        t: {d[0]: _bar(399), d[1]: _bar(400)} for t in s}
    with pytest.raises(PlanningRefused):
        r.publish()
    r.source.historical_rows.side_effect = bars

    def damage():
        (r.root / "daily" / f"{r.day}.json").write_bytes(b"changed")
        return r.source

    with pytest.raises(PlanningRefused):
        r.publish(source_factory=damage)
    assert not r.path.exists()


def _actions(rows, sealed, *, prior=()):
    def capture(day, records):
        return rc1_actions.Capture(*action_window(day, day), {"cash_dividends": records})

    return auto._actions(feed(cash_dividends=rows), DAY, {"id": listing()},
                         capture(DAY - timedelta(days=1), prior), capture(DAY, sealed))


def test_ordinary_cash_requires_both_matching_terms_and_independent_price_effect():
    ordinary = _actions([CASH], [CASH])
    assert ordinary["id"].per_share == CASH["rate"] and str(ordinary["id"].payable) == CASH["payable_date"]
    before = DAY - timedelta(days=1)

    def prices(day):
        quote = rc1_prices.Quotes(raw_open="400", signal_open="400", bars=[
            dict(session=str(day), raw_close="400", signal_close=400., volume=1000000.)])
        return rc1_prices.Prices((day,), {"XY": quote}, {})

    for rate in (D("0.57"), D(0), D(1)):
        source = Mock()
        source.historical_rows.side_effect = [
            {"XY": {before: _bar(400), DAY: _bar(400)}},
            {"XY": {before: _bar(400 - rate), DAY: _bar(400)}}]
        args = source, {"id": listing()}, ordinary, prices(before), prices(DAY)
        if rate == CASH["rate"]:
            assert auto._prices(*args)
        else:
            with pytest.raises(PlanningRefused):
                auto._prices(*args)


@pytest.mark.parametrize("fresh,original", [
    ([], [CASH]), ([CASH], []), ([CASH], [dict(CASH, payable_date=str(DAY))]),
    ([CASH], [dict(CASH, id=str(UUID(int=104)))]), ([CASH, CASH], [CASH]),
    ([], [dict(CASH, symbol="OTHER")]),
])
def test_missing_extra_changed_or_ambiguous_action_blocks(fresh, original):
    with pytest.raises(PlanningRefused):
        _actions(fresh, original)


@pytest.mark.parametrize("rows", [[], [dict(CASH, rate=D("1"))]])
def test_cannot_drop_or_change_an_already_announced_dividend(rows):
    with pytest.raises(PlanningRefused):
        _actions(rows, rows, prior=[CASH])
    assert _actions([CASH], [CASH], prior=[CASH])


@pytest.mark.parametrize("change", [
    dict(foreign=True), dict(special=True), dict(currency="EUR"), dict(due_bill_on_date=str(DAY)),
    dict(cusip="NOTKNOWN1"), dict(ex_date=str(DAY - timedelta(days=1))),
])
def test_matching_unreviewable_or_late_records_still_block(change):
    rows = [dict(CASH, **change)]
    with pytest.raises(PlanningRefused):
        _actions(rows, rows)


def test_new_stock_requires_unique_dated_cusip_and_both_catalogs(ready):
    r = ready
    sid, row = next(iter(r.directory.items()))
    ticker = row["ticker"]
    entry = dict(security_id=sid, issuer_id=row["issuer_id"])
    plan = dict(action_tickers={sid: ticker}, shadow_book=dict(entries=[entry], holdings=[]))
    yesterday, today = (r.catalogs[day] for day in r.days[-2:])
    history = dict(CASH, symbol=ticker, ex_date=str(yesterday.session), process_date=str(yesterday.session),
                   cusip=row["cusip"])
    get = r.source._get_json.side_effect
    rows = [history]
    r.source._get_json.side_effect = lambda o, p, q: get(o, p, q) if o == PAPER_ORIGIN else dict(
        corporate_actions=dict(cash_dividends=rows), next_page_token=None)
    args = r.source, plan, False, yesterday, today, {}
    assert auto._listings(*args)[sid].model_dump(mode="json") == row
    with pytest.raises(PlanningRefused):
        auto._listings(*args[:4], replace(today, entries={}), {})
    rows.clear()
    with pytest.raises(PlanningRefused):
        auto._listings(*args)


@pytest.mark.parametrize("missing", [False, True])
def test_interrupted_review_requires_exact_receipt_even_after_publication(ready, missing):
    r = ready
    assert r.publish() == "published"
    path = rc1_daily.receipt_path(r.root, r.day)
    original = path.read_bytes()
    receipt = rc1_daily.Receipt.model_validate_json(original)
    replacement = receipt.model_copy(update={"captured_at": r.now() - timedelta(seconds=1)}).encode()
    initial = counts(r)
    if missing:
        path.unlink()
    else:
        path.write_bytes(replacement)
        rc1_daily.verify_day(r.db, r.root, r.day)  # Valid catalog and inputs, but a different receipt.
    with pytest.raises(PlanningRefused):
        r.publish(source_factory=Mock(side_effect=AssertionError))
    assert recover(r)["status"] == recover(r, True)["status"] == "blocked"
    assert rc1_rehearsal.run(r.dsn, r.day, str(r.account), r.root, r.path, now=r.now())["status"] == "blocked"
    assert counts(r) == initial and path.exists() != missing
    path.write_bytes(original)
    assert recover(r, True)["replayed"] == 1
    if missing:
        path.unlink()
        with pytest.raises(PlanningRefused):
            rc1_daily.capture_day(r.db, r.root, r.day, r.now(), clock=r.now)
    else:
        path.write_bytes(replacement)
    assert recover(r)["status"] == "blocked"
    with pytest.raises(PlanningRefused):
        rc1_restart.verify_published_receipts(r.db, r.root)


def test_truncated_machine_reference_cannot_be_used_as_a_manual_review(ready):
    r = ready
    assert r.publish() == "published"
    data = json.loads(r.path.read_bytes())
    assert len(data["reference"]) == 80
    r.path.write_text(json.dumps(dict(data, reference=data["reference"][:-1])))
    assert recover(r)["status"] == recover(r, True)["status"] == "blocked"
