import json
from pathlib import Path
import sys

from formation_case import formation_case
from stocker_batch.__main__ import main
from stocker_batch.paper_bootstrap import bootstrap_ranking
from stocker_batch.formation import plan_initial_formation
from stocker_batch.ranking import select_candidate


def test_initial_formation_plans_twenty_buys_on_the_same_close(tmp_path, monkeypatch, capsys):
    expected = json.loads(Path(__file__).with_name("fixtures").joinpath("v5-formation.expected.json").read_text())
    assert expected["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    prepared = formation_case()
    package = tmp_path / "first-close.json"
    package.write_text(prepared.model_dump_json(by_alias=True))
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "plan-initial-formation", str(package)])
    assert main() == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["close_session"] == "2026-12-07" and plan["target_session"] == "2026-12-08"
    assert plan["shadow_cash"] == "125000"
    assert len(plan["entries"]) == 20
    assert plan["entries"] == expected["entries"]
    assert select_candidate(bootstrap_ranking(prepared)).selected == expected["entries"][0]["security_id"]


def test_initial_formation_waits_for_the_minimum_eligible_population():
    prepared = formation_case()
    fewer = {sid: listing for sid, listing in prepared.window.securities.items() if sid != "S24"}
    window = prepared.window.model_copy(update={"securities": fewer})
    assert plan_initial_formation(prepared.model_copy(update={"window": window}))["entries"] == []
