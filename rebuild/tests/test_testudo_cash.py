"""Mixed preopening evidence, using offline activity pages only."""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from stocker_batch import rc1_opening_cash as cash, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_delayed_fees import FRIDAY, MONDAY, SATURDAY, TODAY, fee, scenario
from test_rc1_opening_cash import LINKS, postings
from test_testudo_account import client, inventory


def observation(client):
    client.session = MONDAY
    client.cash = Decimal("400.99")
    pages = {SATURDAY: [fee("TAF", trade=FRIDAY, posted=SATURDAY)],
             SATURDAY + timedelta(days=1): [], MONDAY: postings(MONDAY)}
    links = tuple(cash.Link.model_validate(row) for row in LINKS)
    return inventory(client), pages, links


def test_weekend_fee_gross_credit_and_tax_use_only_posted_cash(client):
    account, pages, links = observation(client)
    review = cash.dated(account, Decimal(400), pages, links=links)
    assert len(review.links) == 2 and review.fees[0].posted == SATURDAY
    assert review.previous_cash == 400 and account.cash == Decimal("400.99")
    client.pages = pages
    bound = account.model_copy(update={"cash_review": review})
    events = v3_broker.capture(MONDAY, pages[MONDAY])
    assert len(cash.confirm(bound, events, client=client)) == 2
    pages[SATURDAY][0]["net_amount"] = "-0.02"
    with pytest.raises(PaperReadBlocked):
        cash.confirm(bound, events, client=client)


@pytest.mark.parametrize("fault", ["partial", "duplicate", "reversal", "wrong_day", "missing_page",
                                    "no_fee", "unexplained", "unlinked", "no_tax"])
def test_mixed_inconsistent_evidence_stops_sizing(client, fault):
    account, pages, links = observation(client)
    if fault == "partial":
        pages[MONDAY][0]["net_amount"] = "1.23"
    if fault == "duplicate":
        pages[SATURDAY][0]["id"] = pages[MONDAY][0]["id"]
    if fault == "reversal":
        pages[MONDAY][0]["net_amount"] = "-1.25"
    if fault == "wrong_day":
        pages[MONDAY][0]["date"] = str(FRIDAY)
    if fault == "missing_page":
        pages.pop(SATURDAY + timedelta(days=1))
    if fault == "no_fee":
        pages[SATURDAY] = []
    if fault == "unexplained":
        account = account.model_copy(update={"cash": Decimal(401)})
    if fault == "unlinked":
        links = ()
    if fault == "no_tax":
        pages[MONDAY].pop()
    with pytest.raises((PaperReadBlocked, ValueError)):
        cash.dated(account, Decimal(400), pages, links=links)


def test_repeated_fee_code_needs_distinct_orders_and_real_prior_fills(journal, monkeypatch):
    client, history, run = scenario(journal, monkeypatch)
    day = TODAY
    fills = [row["order_id"] for row in history[OPEN] if row["activity_type"] == "FILL"]
    assert len(set(fills)) == 2
    history[day] = [dict(fee("CAT"), id=str(i), order_id=order) for i, order in enumerate(fills)]
    client.cash -= Decimal("0.02")
    for wrong in (fills[0], str(UUID(int=999))):
        history[day][1]["order_id"] = wrong
        with pytest.raises(PaperReadBlocked):
            run(day)
    history[day][1]["order_id"] = fills[1]
    assert len(run(day)["proposal"]["account"]["cash_review"]["fees"]) == 2


def test_same_page_mixed_requires_exact_asset_and_amount(client):
    account, pages, links = observation(client)
    pages[SATURDAY] = []
    pages[MONDAY].append(fee("TAF", trade=FRIDAY, posted=MONDAY))
    assert cash.dated(account, Decimal(400), pages, links=links).fees[0].posted == MONDAY
    pages[MONDAY][0]["symbol"] = "OTHER"
    with pytest.raises(PaperReadBlocked):
        cash.dated(account, Decimal(400), pages, links=links)


@pytest.mark.parametrize("index", [0, 1])
def test_credit_and_withholding_cannot_contradict_reviewed_asset(client, index):
    account, pages, links = observation(client)
    rows = pages[MONDAY]
    asset = account.assets[rows[index]["symbol"]]
    rows[index]["asset_id"] = str(asset)
    review = cash.dated(account, Decimal(400), pages, links=links)
    bound = account.model_copy(update={"cash_review": review})
    rows[index]["asset_id"] = None
    assert cash.dated(account, Decimal(400), pages, links=links) == review
    for wrong in (str(UUID(int=999999)), "", 42):
        rows[index]["asset_id"] = wrong
        with pytest.raises(PaperReadBlocked):
            cash.dated(account, Decimal(400), pages, links=links)
        with pytest.raises(PaperReadBlocked):
            cash.confirm(bound, v3_broker.capture(MONDAY, rows))
