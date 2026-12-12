from datetime import date
import json
from pathlib import Path
import sys

import pytest

from ranking_window_cases import windows
from stocker_batch.__main__ import main
from stocker_batch.paper_bootstrap import PaperBootstrap, bootstrap_ranking, prepare_bootstrap
from stocker_batch.planning import PlanningRefused


@pytest.fixture
def retained(tmp_path):
    for data, _ in windows():
        window = {"schema": "stocker.paper-price-window/1", "session": data["session"], "securities": data["securities"]}
        (tmp_path / f"{data['session']}.json").write_text(json.dumps(window))
    prior = tmp_path / "prior.json"
    prior.write_text(json.dumps({
        "session": "2026-09-29", "cash": "99900", "peak_nav": "100000", "receivables": "0",
        "controller_mode": "full-risk-no-episode", "pending_intents": [],
        "positions": {"HELD": {"shares": "1", "peak_signal_close": "100",
                              "sessions_held": 7, "review_completed": True}},
    }))
    return tmp_path, prior


def test_prepare_bootstrap_replays_the_pinned_orders_and_keeps_the_shadow_start(retained, monkeypatch, capsys):
    directory, prior = retained
    monkeypatch.delenv("STOCKER_PAPER_DSN", raising=False)
    monkeypatch.setattr(sys, "argv", ["stocker_batch", "prepare-paper-bootstrap", "2026-09-30", str(prior), str(directory)])
    assert main() == 0
    output = capsys.readouterr()
    assert not output.err
    prepared = PaperBootstrap.model_validate_json(output.out)
    reference = json.loads((Path(__file__).with_name("fixtures") / "v5-ranking-window.expected.json").read_bytes())
    expected = {row["session"]: row for row in reference["sessions"]}
    frame = bootstrap_ranking(prepared)
    assert {order.session: list(order.order) for order in frame.previous} == {
        session: expected[session]["durable_order"] for session in ("2026-09-24", "2026-09-25", "2026-09-28", "2026-09-29")
    }
    assert frame.formation_started and frame.held_issuers == {"HELD": "ISSUER-HELD"}
    assert prepared.prior.model_dump(mode="json") == json.loads(prior.read_bytes())
    assert main() == 0
    assert capsys.readouterr().out == output.out


def test_prepare_bootstrap_builds_an_explicit_cash_only_seed(retained, monkeypatch, capsys):
    directory, prior = retained
    command = ["stocker_batch", "prepare-paper-bootstrap", "2026-09-30"]
    monkeypatch.setattr(sys, "argv", [*command, str(directory), "--cash-usd", "125000"])
    assert main() == 0
    prepared = PaperBootstrap.model_validate_json(capsys.readouterr().out)
    assert prepared.portfolio_initialized is False
    assert prepared.prior.model_dump(mode="json") == {
        "session": "2026-09-29", "cash": "125000", "peak_nav": "125000", "receivables": "0",
        "controller_mode": "full-risk-no-episode", "pending_intents": [], "positions": {},
    }
    for args in ([str(directory), "--cash-usd", "0"], [str(prior), str(directory), "--cash-usd", "125000"],
                 [str(directory), "--cash-usd", "125000", "--portfolio-initialized"]):
        monkeypatch.setattr(sys, "argv", [*command, *args])
        assert main() == 1
        output = capsys.readouterr()
        assert not output.out and json.loads(output.err)["reason"] == "PAPER_BOOTSTRAP_PRIOR_INVALID"


@pytest.mark.parametrize(("change", "reason"), [
    ("gap", "PAPER_RANKING_WINDOW_MISSING"),
    ("stale", "PAPER_RANKING_SESSION_MISMATCH"),
    ("holding-missing", "RANKING_WINDOW_MARKS"),
    ("state-gap", "SESSION_GAP"),
    ("conflicting-seed", "PAPER_BOOTSTRAP_SEED_CONFLICT"),
])
def test_prepare_bootstrap_blocks_inconsistent_inputs(retained, change, reason):
    directory, prior = retained
    session = "2026-09-30"
    latest = directory / f"{session}.json"
    data = json.loads(latest.read_bytes())
    if change == "gap":
        (directory / "2026-09-28.json").unlink()
    elif change == "stale":
        (directory / "2026-09-28.json").write_bytes((directory / "2026-09-25.json").read_bytes())
    elif change == "holding-missing":
        del data["securities"]["HELD"]
    elif change == "state-gap":
        state = json.loads(prior.read_bytes())
        state["session"] = "2026-09-28"
        prior.write_text(json.dumps(state))
    else:
        data["seed"] = {"formation_started": False, "orders": [
            {"session": day, "order": []} for day in ("2026-09-24", "2026-09-25", "2026-09-28", "2026-09-29")
        ]}
    latest.write_text(json.dumps(data))
    with pytest.raises(PlanningRefused) as blocked:
        prepare_bootstrap(date.fromisoformat(session), prior, directory)
    assert blocked.value.reason == reason
