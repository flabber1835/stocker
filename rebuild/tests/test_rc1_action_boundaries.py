"""Keep overlapping corporate action identities distinct from their common date."""

from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_history, v3_feed
from stocker_batch.planning import PlanningRefused
from test_rc1_formation_leaders import DAY as EX, identity, leaders, panel, terms
from test_v3_feed import DAY, ID, listing, feed


def test_same_day_action_evidence_cannot_establish_continuation(tmp_path):
    data = panel()
    asset = next(iter(data.stocks.values())).asset
    row = dict(terms(asset, "spin_offs"), process_date=str(EX))
    rights = dict(row, id=str(UUID(int=444)), new_symbol="RIGHT")
    groups = {"spin_offs": [row], "rights_distributions": [rights]}
    rc1_actions._validate(groups, EX, EX, set())
    data.boundaries.update(rc1_history.action_index(groups))
    events = data.boundaries[asset.ticker]
    assert len(events) == 2
    assert {e.identity for e in events} == {rc1_actions.fingerprint(kind, values[0])
                                            for kind, values in groups.items()}
    assert events == rc1_history.action_index(dict(reversed(groups.items())))[asset.ticker]
    (tmp_path / "event-links").mkdir()
    client = Mock()
    client.request.return_value = identity(asset)
    assert leaders.capture(tmp_path, data, groups, object(), client) == {}
    client.request.assert_not_called()


def test_equal_ratios_from_distinct_splits_are_not_one_adjustment():
    from test_rc1_history import BRK, DAYS, END, sample

    row = dict(symbol=BRK.ticker, old_rate="1", new_rate="2", ex_date=str(DAYS[2]))
    actions = rc1_history.action_index({"forward_splits": [
        dict(row, id=str(UUID(int=i))) for i in (1, 2)]})
    with pytest.raises(PlanningRefused):
        rc1_history.screen(sample(10, 10, 20, 20, 20), actions, END)
    with pytest.raises(PlanningRefused):
        rc1_history.confirm_retained(sample(10, 10, 20, 20, 20), actions[BRK.ticker])


@pytest.mark.parametrize("effective", [{}, {"effective_date": None}, {"effective_date": str(DAY)}])
def test_reviewed_split_with_optional_date(effective):
    old = listing().model_copy(update={"session": DAY - timedelta(days=1)})
    new = listing(cusip="999999999", asset_id=UUID(int=501))
    review = v3_feed.SplitChange(security_id="s", previous=old, current=new, provider_id=ID,
                                 ratio="0.1", reference="dated terms")
    row = dict(id=ID, symbol="XY", old_cusip=old.cusip, new_cusip=new.cusip,
               ex_date=str(DAY), process_date=str(DAY), old_rate=D(10), new_rate=D(1))

    def observe(fields):
        return v3_feed.observe(feed(reverse_splits=[row | fields]), DAY, {"s": new}, split_changes=(review,))

    assert len(observe(effective)) == 1
    with pytest.raises(PlanningRefused):
        observe({"effective_date": str(old.session)})
    with pytest.raises(PlanningRefused):
        conflict = dict(row, ex_date=str(old.session), effective_date=str(DAY))
        v3_feed.observe(feed(reverse_splits=[conflict]), DAY, {"s": new})
