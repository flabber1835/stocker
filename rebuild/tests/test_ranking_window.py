from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

from ranking_window_cases import CASE, SOURCE_CASE, windows
from stocker_batch.__main__ import main
from stocker_batch.ranking import FrozenRanking, MINIMUM_LEADERS, select_candidate
from stocker_batch.ranking_window import RankingWindow, compile_ranking


def input_for(data, previous_dates):
    return {**data, "previous": [{"session": day, "order": []} for day in previous_dates],
            "formation_started": False}


def test_generated_windows_replay_pinned_production_features_and_admissions():
    expected = json.loads((Path(__file__).with_name("fixtures") / "v5-ranking-window.expected.json").read_bytes())
    assert expected["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    assert expected["reference_case"] == SOURCE_CASE
    assert expected["fixture_sha256"] == hashlib.sha256(CASE.read_bytes()).hexdigest()

    results, history = [], {}
    formation_started = False
    for data, previous_dates in windows():
        data["previous"] = [{"session": day, "order": history[day] if day in history else []} for day in previous_dates]
        data["formation_started"] = formation_started
        frame = compile_ranking(RankingWindow.model_validate(data))
        decision = select_candidate(frame)
        signals = {
            sid: [format(value, ".13g") for value in row.signals.model_dump().values()]
            for sid, row in frame.securities.items() if row.signals is not None
        }
        history[frame.session] = list(decision.durable_order)
        formation_started = formation_started or len(signals) >= MINIMUM_LEADERS
        results.append({
            "session": frame.session,
            "signals_sha256": hashlib.sha256(json.dumps(signals, sort_keys=True).encode()).hexdigest(),
            "formation_started": formation_started,
            "durable_order": list(decision.durable_order),
            "fresh_order": list(decision.fresh_order),
            "selected": decision.selected,
        })
        if frame.session == "2026-09-29":
            assert frame.previous[-1].session == "2026-09-28"
            assert frame.previous[-1].order and results[-2]["selected"] is None
            assert decision.rejected == (("S025", "ISSUER_CONFLICT"), ("S024", "REJECT_SECURITY_COOLDOWN"))
    assert results == expected["sessions"]


def test_window_uses_raw_liquidity_and_preserves_exact_zero_freshness():
    data, dates = list(windows())[-1]
    for bar in data["securities"]["BBB"]["bars"][-20:]:
        bar.update(raw_close="20", volume=1_000_000)
    data["securities"]["BBB"]["bars"][-1]["signal_close"] = data["securities"]["BBB"]["bars"][-22]["signal_close"]
    data["securities"]["S005"]["bars"].pop(-2)
    data["securities"]["S006"]["bars"][-18]["volume"] = None
    frame = compile_ranking(RankingWindow.model_validate(input_for(data, dates)))
    assert frame.securities["BBB"].signals.recent == 0
    assert frame.securities["S005"].signals is None and frame.securities["S005"].raw_close is not None
    assert frame.securities["S006"].signals is None
    assert "6400999" not in frame.securities


@pytest.mark.parametrize("start", [0, 1, -1])
def test_signal_requires_listing_coverage_from_the_first_bar(start):
    data, dates = list(windows())[-1]
    listing = data["securities"]["BBB"]
    listing["first_session"] = listing["bars"][start]["session"]
    frame = compile_ranking(RankingWindow.model_validate(input_for(data, dates)))
    row = frame.securities["BBB"]
    assert (row.signals is not None) == (start == 0)
    assert str(row.raw_close) == listing["bars"][-1]["raw_close"]


def test_an_expired_listing_cannot_claim_the_current_ticker():
    data, dates = list(windows())[-1]
    original = data["securities"]["6400999"]
    data["securities"]["NEW"] = {**original, "issuer_id": "NEW", "first_session": data["session"],
                                 "last_session": None, "bars": [{"session": data["session"], "raw_close": "50",
                                                               "signal_close": 50, "volume": 1_000_000}]}
    frame = compile_ranking(RankingWindow.model_validate(input_for(data, dates)))
    assert "6400999" not in frame.securities
    assert frame.securities["NEW"].ticker == "FJDI" and frame.securities["NEW"].signals is None


@pytest.mark.parametrize("bad_input", [None, "duplicate", "history"])
def test_generate_ranking_cli_has_a_clean_output_contract(tmp_path, monkeypatch, capsys, bad_input):
    data, dates = list(windows())[-1]
    payload = input_for(deepcopy(data), dates)
    if bad_input == "duplicate":
        bars = payload["securities"]["S003"]["bars"]
        bars[-1] = bars[-2]
    if bad_input == "history":
        payload["previous"][0]["session"] = "2026-09-01"
    source = tmp_path / "window.json"
    source.write_text(json.dumps(payload))
    monkeypatch.delenv("STOCKER_PLANNING_DSN", raising=False)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "generate-ranking", str(source)])
    exit_code = main()
    output = capsys.readouterr()
    if bad_input is None:
        assert exit_code == 0 and not output.err
        frame = FrozenRanking.model_validate_json(output.out)
        assert frame.session == data["session"] and frame.securities["S003"].signals is not None
        assert main() == 0
        assert capsys.readouterr().out == output.out
    else:
        assert exit_code == 1 and not output.out
        assert json.loads(output.err)["reason"] == ("RANKING_WINDOW_BARS" if bad_input == "duplicate" else "RANKING_WINDOW_HISTORY")
