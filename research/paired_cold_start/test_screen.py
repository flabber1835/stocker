"""The sensitivity screen is independent of holdings and cannot change the primary inputs."""

import json
from types import SimpleNamespace

import pytest

from research.paired_cold_start import __main__ as cli, screen
from research.paired_cold_start.test_rebuilt import DAYS, DIGEST, _panel
from stocker_batch.planning import PlanningRefused


def test_same_rules_for_all_names_and_no_primary_mutation():
    panel = _panel()
    first, second, third, last = list(panel.stocks)[:3] + [list(panel.stocks)[-1]]
    panel.events[DAYS[300], first] = [("cash_dividends", {}, False)]
    panel.events[DAYS[-1], last] = [("cash_dividends", {}, False)]
    panel.boundaries[panel.stocks[second].asset.ticker] = [SimpleNamespace(session=DAYS[301], ratio=None)]
    panel.boundaries[panel.stocks[third].asset.ticker] = [SimpleNamespace(session=DAYS[301], ratio=2.)]
    selected, derived, counts = screen.action_sample(panel, DIGEST)
    assert set(panel.stocks) - set(selected.stocks) == {first, second, last}
    assert len(panel.stocks) == 30 and counts["stocks"] == 27
    assert selected.stocks[third] is panel.stocks[third]
    assert counts["excluded"] == 3 and counts["parent"] == DIGEST
    assert derived != DIGEST and derived == screen.action_sample(panel, DIGEST)[1]
    assert derived != screen.action_sample(panel, "b" * 64)[1]
    with pytest.raises(PlanningRefused):
        screen.rc1_formation._actions(panel, DAYS[300], first)
    del panel.events[DAYS[300], first]
    assert derived != screen.action_sample(panel, DIGEST)[1]


def test_unexpected_error_never_treated_as_an_exclusion(monkeypatch):
    panel = _panel()
    panel.events[DAYS[300], next(iter(panel.stocks))] = []

    def error(*args):
        raise PlanningRefused("OTHER", "Stop")

    monkeypatch.setattr(screen.rc1_formation, "_actions", error)
    with pytest.raises(PlanningRefused, match="Stop"):
        screen.action_sample(panel, DIGEST)


@pytest.mark.parametrize("screened", [False, True])
def test_record_uses_only_the_explicitly_requested_sample(monkeypatch, tmp_path, capsys, screened):
    panel = _panel()
    panel.events[DAYS[300], next(iter(panel.stocks))] = [("cash_dividends", {}, False)]
    monkeypatch.setattr(cli.acquisition, "offline", lambda root, digest: (panel, {}))
    expected = screen.action_sample(panel, DIGEST)[1] if screened else DIGEST
    from research.paired_cold_start import rebuilt

    def read_arm(actual, benchmarks, digest):
        assert len(actual.stocks) == 30 - int(screened) and digest == expected
        return iter([{"session": str(DAYS[299])}])

    def inspect(path, days, digest, rows, *, engine):
        assert digest == expected and engine == "rebuild"
        assert list(rows) == [{"session": str(DAYS[299])}]

    monkeypatch.setattr(rebuilt, "run", read_arm)
    monkeypatch.setattr(cli.results, "record", inspect)
    args = ["record", "rebuild", str(tmp_path / "inputs"), DIGEST, str(tmp_path / "out")]
    assert cli.main(args + (["--screen-actions"] if screened else [])) == 0
    assert json.loads(capsys.readouterr().out)["digest"] == expected
    assert len(panel.stocks) == 30
