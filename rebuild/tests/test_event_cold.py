"""One synthetic 426-session acquisition, publication and offline handover."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import postgres, rc1_actions, rc1_cold_start as cold, rc1_handover, rc1_project
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_cash_buyer_study import _page
from test_figi_cache import YES
from test_rc1_cold_start import environment, offline
from test_rc1_formation import CASH, D
from test_rc1_formation_dividends import case, EX
from test_review_dividends import classify
from test_rc1_handover import database, DAY, SIM
from test_rc1_online import ROWS


STOCK = ROWS[0]
ADR = YES.model_copy(update={"kind": "ADR", "broad": "Depositary Receipt"})
CASH_ROW = dict(id=str(UUID(int=777)), symbol=STOCK["symbol"], cusip="594918104", process_date=str(DAY),
                ex_date=str(DAY), record_date=str(DAY), payable_date=str(DAY + timedelta(days=7)),
                foreign=True, special=False, rate=D(1))


def _pages(origin, path, params):
    if path == rc1_actions.PATH:
        events = [CASH_ROW] if params["start"] <= str(DAY) <= params["end"] else []
        return dict(corporate_actions={"cash_dividends": events}, next_page_token=None)
    page = _page(origin, path, params)
    for bar in page.get("bars", {}).get(STOCK["symbol"], ()):
        if params["adjustment"] == "dividend" and bar["t"][:10] < str(DAY):
            bar["c"] = (bar["c"] * D(523) / D(524)).quantize(D(".000001"))
        bar.update(h=bar["c"], l=bar["c"], o=bar["c"])
    return page


def test_fresh_cold_start_carries_unpriced_right_into_verified_handover(database, tmp_path, monkeypatch):
    def get(path, *, allow_missing=False):
        if path == "/v2/assets/" + CASH_ROW["cusip"] and allow_missing:
            return STOCK
        assert path == "/v2/assets?status=active&asset_class=us_equity"
        return ROWS

    monkeypatch.setattr("socket.socket.connect", lambda *_: pytest.fail("network access"))
    close = closing_calendar(DAY).session_close(DAY).to_pydatetime()
    monkeypatch.setattr(cold.inputs, "now", lambda: close + timedelta(hours=1))
    client, source, mapper = Mock(), Mock(), Mock()
    client.request.side_effect = get
    source._get_json.side_effect = _pages
    mapper.lookup.side_effect = lambda batch: tuple(ADR if str(s.asset_id) == STOCK["id"] else YES for s in batch)
    monkeypatch.setattr(cold.alpaca_paper, "client_from_environment", lambda: client)
    monkeypatch.setattr(cold.rc1_online, "Source", lambda: source)
    monkeypatch.setattr(cold.figi, "Mapper", lambda: mapper)
    root = tmp_path / "fresh"
    formed = cold.run(root, DAY, CASH)
    offline(monkeypatch)
    assert json.loads((root / "request.json").read_bytes())["version"] == 2
    assert cold.run(root, DAY, CASH, verify=True) == formed | {"status": "verified"}
    report = json.loads((root / cold.REPORT).read_bytes())
    assert report["version"] == "rc1-formation-5" and len(report["trail"]) == 127
    book = report["book"]
    right, = book["pending"]
    assert right["notice"]["security_id"] == STOCK["id"] and right["notice"]["confirmed_price"]
    assert right["notice"]["sources"][0]["provider_id"] == CASH_ROW["id"]
    assert D(right["shares"]) == sum(D(h["shares"]) for h in book["holdings"] if h["security_id"] == STOCK["id"])
    assert not book["claims"] and D(book["cash"]) == D(report["trail"][-2]["cash"])
    args = database, root, DAY, CASH, SIM, formed["sha256"]
    saved = rc1_handover.publish(*args)
    assert saved["status"] == "published" and rc1_handover.publish(*args) == saved
    plan = rc1_project.project(database, DAY, SIM, CASH)["plan"]
    assert plan["shadow_book"] == book
    assert database.execute("SELECT balance FROM stocker_sim.cash").fetchall() == [(CASH,)]
    assert not database.execute("SELECT 1 FROM stocker_sim.claims").fetchone()


def test_previous_interpreter_reproduces_a_pre_migration_report(case):
    data, key, row, _ = case
    classify(data, key)
    row.update(record_date=str(EX))
    # Recorded before switching formation, with the original loop at 0c6b5c558.
    digest = "09a8985bc8672ce792c3f76205761916c0c0dea88c977533c959123cf5b5639e"
    previous = cold.formation.verify_legacy(data, CASH)
    assert sha256(postgres.canonical_json(previous)).hexdigest() == digest
    current = cold.formation.replay(data, CASH)
    assert current["trail"][:-1] == previous["trail"][:-1]
    assert current["book"]["pending"] and not previous["book"].get("pending")


def _old_acquisition(environment):
    root, client, source, mapper, _ = environment
    universe = cold.inputs.directory(root, DAY, client)
    record = dict(session=str(DAY), cash=str(CASH), start=sha256((root / "start.gz").read_bytes()).hexdigest())
    original = postgres.canonical_json(dict(record, version=1))
    (root / "request.json").write_bytes(original)
    cold.acquire(root, DAY, CASH, client, source, mapper, resume=True)
    assert (root / "request.json").read_bytes() == original
    return root, universe, cold._receipt(root)


def test_sealed_request_without_report_always_uses_current_rules(environment, monkeypatch):
    root, _, digest = _old_acquisition(environment)
    offline(monkeypatch)
    monkeypatch.setattr(cold.formation, "verify_legacy", lambda *_: pytest.fail("legacy fallback"))
    for broken in (Mock(side_effect=cold.inputs.invalid()), Mock(return_value={"version": "rc1-formation-3"})):
        with monkeypatch.context() as failed:
            failed.setattr(cold.formation, "replay", broken)
            with pytest.raises(PlanningRefused):
                cold.run(root, DAY, CASH, resume=True)
        assert not (root / cold.REPORT).exists() and cold._receipt(root) == digest
    formed = cold.run(root, DAY, CASH, resume=True)
    assert json.loads((root / cold.REPORT).read_bytes())["version"] == "rc1-formation-5"
    assert formed["inputs"] == digest and cold.run(root, DAY, CASH, verify=True)["sha256"] == formed["sha256"]


def test_v4_is_verifiable_but_cannot_start_a_new_journal(environment, database, monkeypatch):
    panel = replace(environment[-1].return_value, bill=D("91.53"))
    key = str(UUID(int=1))
    stock = panel.stocks[key]
    ex = panel.days[299]
    ranked, prices = cold.formation.v3_warmup.ranking(panel.histories(298), 298)
    assert key in cold.formation.v3_warmup.follow(None, ranked, prices).prices
    row = dict(id=str(UUID(int=444)), source_symbol=stock.asset.ticker, new_symbol="CHILD",
               process_date=str(ex), ex_date=str(ex))
    panel.boundaries.update(cold.formation.rc1_history.action_index({"spin_offs": [row]}))
    environment[-1].return_value = panel
    root, universe, digest = _old_acquisition(environment)
    offline(monkeypatch)
    with pytest.raises(PlanningRefused) as blocked:
        cold.run(root, DAY, CASH, resume=True)
    assert blocked.value.reason == "RC1_CONTINUING_LEADER_UNPROVEN"
    assert not (root / cold.REPORT).exists() and cold._receipt(root) == digest
    # The old end-of-window screen erased the entire prefix through ex-date.
    # Build its expected result independently using a listing that starts just afterward.
    control = replace(panel, boundaries={}, stocks=panel.stocks | {key: replace(stock, first=panel.days[300])})
    report = cold.formation.replay(control, CASH) | {"version": "rc1-formation-4"}
    assert cold.formation.verify_v4(panel, CASH) == report
    report.update(session=str(DAY), inputs=digest, classifications=cold.inputs.classify(root, universe, None),
                  listings=len(universe), verified=len(panel.stocks), action_scope=rc1_actions.DELIVERY_SCOPE)
    original = postgres.canonical_json(report)
    path = root / cold.REPORT
    path.write_bytes(original)
    monkeypatch.setattr(cold.formation, "replay", lambda *_: pytest.fail("new rules on old report"))
    digest = sha256(original).hexdigest()
    assert cold.run(root, DAY, CASH, verify=True)["sha256"] == digest
    monkeypatch.setattr(rc1_handover, "_unused", lambda *_: pytest.fail("initial handover"))
    with pytest.raises(PlanningRefused, match="empty offline journal"):
        rc1_handover.publish(database, root, DAY, CASH, SIM, digest)
    assert not database.execute("SELECT 1 FROM stocker_rebuild.rc1_publication").fetchone()
    assert path.read_bytes() == original


def test_old_report_requires_exact_input_binding_and_original_bytes(environment, monkeypatch):
    root, universe, digest = _old_acquisition(environment)
    offline(monkeypatch)
    panel = environment[-1].return_value
    report = cold.formation.verify_legacy(panel, CASH)
    assert report["version"] == "rc1-formation-3"
    report.update(session=str(DAY), inputs=digest, classifications=cold.inputs.classify(root, universe, None),
                  listings=len(universe), verified=len(panel.stocks))
    original = postgres.canonical_json(report)
    path = root / cold.REPORT
    path.write_bytes(original)
    monkeypatch.setattr(cold.formation, "replay", lambda *_: pytest.fail("new rules on old report"))
    assert cold.run(root, DAY, CASH, verify=True)["sha256"] == sha256(original).hexdigest()
    assert path.read_bytes() == original
    path.write_bytes(original + b" ")
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH, verify=True)


@pytest.mark.parametrize("request_version, version, digest", [
    (2, "rc1-formation-3", "sealed"), (1, "rc1-formation-3", "different"), (1, "unknown", "sealed")
])
def test_reject_unknown_or_cross_version_dispatch(tmp_path, request_version, version, digest):
    path = tmp_path / cold.REPORT
    path.write_bytes(postgres.canonical_json(dict(version=version, inputs=digest)))
    with pytest.raises(PlanningRefused):
        cold._reader(request_version, path, "sealed")
