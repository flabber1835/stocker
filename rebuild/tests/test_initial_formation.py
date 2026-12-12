import json
from pathlib import Path
import sys

import pytest

from formation_case import formation_case
from stocker_batch.__main__ import main
from stocker_batch.formation import plan_initial_formation
from stocker_batch.paper_bootstrap import PaperBootstrap, bootstrap_ranking
from stocker_batch.planning import closing_calendar
from stocker_batch.ranking import select_candidate
from stocker_batch.ranking_window import price_axis


@pytest.mark.parametrize(("initialized", "entry_count"), [(False, 20), (True, 1)], ids=["fresh", "formed-back-in-cash"])
def test_cash_only_formation_uses_the_portfolios_first_fill_state(tmp_path, monkeypatch, capsys, initialized, entry_count):
    expected = json.loads(Path(__file__).with_name("fixtures").joinpath("v5-formation.expected.json").read_text())
    assert expected["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    case = formation_case()
    session = case.window.session
    for day in price_axis(session, closing_calendar(session))[-5:]:
        window = case.window if day == session else formation_case(day).window
        (tmp_path / f"{day}.json").write_text(window.model_copy(update={"seed": None}).model_dump_json(by_alias=True))

    prior = tmp_path / "prior.json"
    prior.write_text(case.prior.model_dump_json())
    start = [str(prior), str(tmp_path), "--portfolio-initialized"] if initialized else [
        str(tmp_path), "--cash-usd", "125000",
    ]
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "prepare-paper-bootstrap", session.isoformat(), *start])
    assert main() == 0
    output = capsys.readouterr().out
    prepared = PaperBootstrap.model_validate_json(output)
    assert prepared.prior == case.prior
    assert prepared.portfolio_initialized is initialized and prepared.window.seed.formation_started

    package = tmp_path / "first-close.json"
    package.write_text(output)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "plan-initial-formation", str(package)])
    assert main() == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["close_session"] == "2026-12-07" and plan["target_session"] == "2026-12-08"
    assert plan["shadow_cash"] == "125000"
    assert len(plan["entries"]) == entry_count
    assert plan["entries"] == expected["formed_entries" if initialized else "entries"]
    assert select_candidate(bootstrap_ranking(prepared)).selected == expected["entries"][0]["security_id"]


def test_unknown_initialization_blocks_offline_planning_without_changing_the_old_package(tmp_path, monkeypatch, capsys):
    legacy = formation_case().model_dump(mode="json", by_alias=True)
    del legacy["portfolio_initialized"]
    prepared = PaperBootstrap.model_validate(legacy)
    assert prepared.model_dump(mode="json", by_alias=True) == legacy
    package = tmp_path / "first-close.json"
    package.write_text(json.dumps(legacy))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "plan-initial-formation", str(package)])
    assert main() == 1
    result = capsys.readouterr()
    assert not result.out and json.loads(result.err)["reason"] == "FORMATION_INITIALIZATION_UNKNOWN"


def test_initial_formation_waits_for_the_minimum_eligible_population():
    prepared = formation_case()
    fewer = {sid: listing for sid, listing in prepared.window.securities.items() if sid != "S24"}
    window = prepared.window.model_copy(update={"securities": fewer})
    assert plan_initial_formation(prepared.model_copy(update={"window": window}))["entries"] == []
