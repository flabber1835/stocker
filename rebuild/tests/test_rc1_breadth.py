from dataclasses import replace

import pytest

from stocker_batch import rc1_breadth as breadth

SPY = tuple((i % 7 - 3) / 100 for i in range(252))


def member(name, mark=100., peak=105., age=12):
    prior = tuple(float(100 + i % 3) for i in range(253))
    return breadth.Member(ord(name[0]) - 65, (name, "", name), peak, age, (*prior, mark))


def test_age_gate_and_binary32_lags_use_full_precision_on_the_current_day():
    closes = [100.] * 254
    closes[-64] = 103.
    closes[-22] = 100.000002
    closes[-1] = 100.000001
    young = replace(member("ABC"), closes=tuple(closes))
    assert breadth.measure((young,), SPY) == breadth.Breadth(0., 1.)
    assert breadth.measure((replace(young, age=63),), SPY) == breadth.Breadth(0., 0.)
    assert breadth.measure((), SPY) == breadth.Breadth(0., 0.)


def test_stress_counts_self_and_only_three_closest_peers_in_frozen_tie_order(monkeypatch):
    calls = []
    def tied(left, right):
        calls.append(1)
        return .145
    monkeypatch.setattr(breadth, "_correlation", tied)
    # For Z, A and B are red. C is green. D is the fourth peer.
    rows = (member("Z"), member("D", 104), member("C", 104), member("B", 85), member("A", 85))
    assert breadth.measure(rows, SPY) == breadth.Breadth(3 / 5, 2 / 5)
    assert len(calls) == 10
    assert breadth.measure(rows[::-1], SPY) == breadth.Breadth(3 / 5, 2 / 5)
    monkeypatch.setattr(breadth, "_correlation", lambda a, b: .1449)
    assert breadth.measure(rows, SPY).damaged == 2 / 5


def test_pair_returns_end_yesterday_and_missing_changes_are_never_compacted():
    # Identical past changes support one stressed peer even if the marks now diverge.
    other = member("B", 84)
    self = member("A")
    assert breadth.measure((self, other), SPY).damaged == 1.
    def truncate(lot, start):
        return replace(lot, closes=(None,) * start + lot.closes[start:])
    assert breadth.measure((self, truncate(other, 132)), SPY).damaged == 1.
    assert breadth.measure((self, truncate(other, 133)), SPY).damaged == .5
    old = replace(self, closes=(*self.closes[:121], *((None,) * 132), self.closes[-1]))
    assert breadth.measure((old, truncate(other, 132)), SPY).damaged == .5
    assert breadth.measure((self, other), (0.,) * 252).damaged == .5


def test_inconsistent_or_missing_current_marks_stop_the_measurement():
    lot = member("A")
    for bad in ((lot, lot), (replace(lot, peak=99.),), (replace(lot, closes=lot.closes[:-1]),),
                (replace(lot, closes=(*lot.closes[:-1], None)),)):
        with pytest.raises(ValueError):
            breadth.measure(bad, SPY)
    with pytest.raises(ValueError):
        breadth.measure((lot,), SPY[:-1])


def test_merger_lots_keep_their_own_ages_and_peaks_but_share_one_price_series(monkeypatch):
    from unittest.mock import Mock

    estimate = Mock(wraps=breadth._residuals)
    monkeypatch.setattr(breadth, "_residuals", estimate)
    new = member("TDOC", 104.)
    old = replace(new, slot=4, peak=130., age=139)
    assert breadth.measure((new, old), SPY) == breadth.Breadth(.5, .5)
    estimate.assert_called_once()
    with pytest.raises(ValueError, match="conflicting"):
        breadth.measure((new, replace(old, closes=(*old.closes[:-1], 103.))), SPY)
