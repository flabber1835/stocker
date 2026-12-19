"""Known family, dated participants and authority to use one action are separate checks."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from stocker_batch import rc1_action_index, rc1_actions, rc1_auto_review, rc1_cold_start, rc1_collect
from stocker_batch import rc1_handover, rc1_history, rc1_leaders, v3_feed
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused
from test_rc1_cold_start import environment
from test_rc1_handover import CASH, DAY as END, SIM, database, prepare
from test_v3_feed import CASH as DIVIDEND, DAY, feed, listing
from tools.reviewed_scope import PartyReview, reviewed_index


LATER = str(DAY + timedelta(days=2))
ROW = dict(id=str(UUID(int=8)), symbol="OTHER", process_date=LATER)


@pytest.mark.parametrize("rows", [[], [dict(ROW, effective_date=LATER, parties=[{"symbol": "XY"}])]])
def test_new_family_never_appears_quiet_before_date_or_party_filtering(rows):
    groups = {"unexpected": rows}
    capture = rc1_actions.Capture(*action_window(DAY, DAY), groups)
    # Collection is independent. The unchanged capture remains available for review.
    for frozen in (True, False):
        rc1_actions._validate(groups, capture.start, capture.end, set(), frozen=frozen)
    for read in (
        lambda: rc1_history.action_index(groups),
        lambda: rc1_action_index.build(groups),
        lambda: rc1_leaders._index(groups, str(DAY)),
        lambda: list(rc1_auto_review._scoped(capture, {"XY": listing().cusip})),
        lambda: rc1_auto_review._cash(feed(**groups), {"XY"}, capture.start, capture.end),
        lambda: capture.get(rc1_actions.PATH, dict(symbols="XY", start=str(DAY), end=str(DAY))),
        lambda: v3_feed.observe(capture, DAY, {}),
        lambda: v3_feed.observe(feed(**groups), DAY, {"s": listing()}),
    ):
        with pytest.raises(PlanningRefused) as blocked:
            read()
        assert blocked.value.reason == "RC1_ACTION_SCOPE_UNPROVEN"
    for old in (None, "delivery-v2"):
        assert set(rc1_history.action_index(groups, scope=old)) == ({"OTHER"} if rows else set())


@pytest.mark.parametrize("date", [None, "effective_date", "ex_date"])
def test_redemption_never_credits_cash_or_uses_processing_or_payment_for_its_date(date):
    row = dict(ROW, cusip=listing().cusip, payable_date=str(DAY), rate=DIVIDEND["rate"])
    if date:
        row[date] = str(DAY)
    groups = dict(redemptions=[row])
    index = rc1_action_index.build(groups)
    assert index.events[0].session == (DAY if date else None)
    assert index.related(DAY, "UNRELATED", "000000111") == ()
    if date:
        event, = rc1_history.action_index(groups)["OTHER"]
        assert event.session == DAY and event.ratio is None and event.acquisition is None
    else:
        with pytest.raises(PlanningRefused):
            rc1_history.action_index(groups)
        with pytest.raises(PlanningRefused):
            index.related(DAY, "XY", listing().cusip)
    capture = rc1_actions.Capture(*action_window(DAY, DAY), groups)
    assert not v3_feed.observe(capture, DAY, {"s": listing(ticker="UNRELATED", cusip="000000111")})
    with pytest.raises(PlanningRefused):
        v3_feed.observe(capture, DAY, {"s": listing()})
    exchange = SimpleNamespace(source=listing(), successor=listing(ticker="NEW", cusip="000000111"),
                               provider_id=UUID(int=19))
    _, related = rc1_leaders._index(groups, str(DAY))
    with pytest.raises(PlanningRefused):
        rc1_leaders._check_scope((exchange,), related)


@pytest.mark.parametrize("kind,fields", [
    ("cash_mergers", dict(acquiree_symbol="ACQUIRED", acquirer_cusip=listing().cusip)),
    ("unit_splits", dict(old_symbol="UNIT", new_symbol="NEW", alternate_cusip=listing().cusip)),
])
def test_optional_participant_uses_only_an_existing_dated_pair(kind, fields):
    event = dict(fields, effective_date=str(DAY))
    prior = dict(DIVIDEND, symbol="BEFORE", ex_date=str(DAY - timedelta(days=1)))
    other = dict(DIVIDEND, symbol="OTHER", cusip="000000111")
    late = dict(DIVIDEND, symbol="LATER", ex_date=LATER)
    groups = {kind: [event], "cash_dividends": [late, other, DIVIDEND, prior]}
    original = rc1_history.action_index(groups, scope="delivery-v2")
    result = rc1_history.action_index(groups)
    assert result.keys() - original.keys() == {"XY", "BEFORE"}
    assert result["XY"] == result["BEFORE"]
    change, = result["XY"]
    assert change.identity == rc1_actions.fingerprint(kind, event)
    assert change.session == DAY and change.acquisition is None and change.ratio is None


@pytest.mark.parametrize("missing", ["acquirer_cusip", "acquirer_symbol"])
def test_partial_buyer_is_a_dated_conflict_hint_and_cannot_be_reviewed_as_private(missing):
    row = dict(id=ROW["id"], effective_date=str(DAY), process_date=LATER, acquiree_symbol="TARGET",
               acquiree_cusip="777777777", acquirer_symbol="XY", acquirer_cusip=listing().cusip)
    del row[missing]
    capture = rc1_actions.Capture(*action_window(DAY, DAY), dict(cash_mergers=[row]))
    index = rc1_action_index.build(capture.groups)
    assert index.related(DAY, "XY", listing().cusip) == index.events
    assert not index.related(DAY, "OTHER", "000000111")
    with pytest.raises(PlanningRefused):
        index.require_complete_roles(DAY)
    index.require_complete_roles(DAY + timedelta(days=1))
    event, = index.events
    extra = PartyReview(name="Buyer", source="https://issuer.example/closing", disposition="private-acquirer")
    completed = replace(event, participants=(*event.participants, extra), incomplete=False)
    with pytest.raises(PlanningRefused):
        reviewed_index(capture, rc1_action_index.Index((completed,)))


def test_only_an_existing_journal_can_reuse_a_delivery_v2_report(database, environment, monkeypatch):
    assert rc1_actions.DELIVERY_SCOPE == "participant-v3"
    with monkeypatch.context() as old, database.transaction(force_rollback=True):
        old.setattr(rc1_actions, "DELIVERY_SCOPE", "delivery-v2")
        root, _, expected = prepare(environment, old)
        args = database, root, END, CASH, SIM, expected
        published = rc1_handover.publish(*args)
        before = rc1_collect.latest(database)
        old.setattr(rc1_actions, "DELIVERY_SCOPE", "participant-v3")
        assert rc1_cold_start.run(root, END, CASH, verify=True)["sha256"] == expected
        assert environment[-1].call_args.kwargs["scope"] == "delivery-v2"
        assert rc1_handover.publish(*args) == published
        assert rc1_collect.latest(database) == before
    with pytest.raises(PlanningRefused) as blocked:
        rc1_handover.publish(*args)
    assert blocked.value.reason == "RC1_HANDOVER_CONFLICT" and rc1_collect.latest(database) is None
