from datetime import date
import json

import pytest

from stocker_batch.dashboard import render


DAY = date(2026, 12, 8)


def sample():
    return dict(session=str(DAY), opening="2026-12-09", mode="shadow", status="observed",
                shadow_nav="125000", shadow_cash="7100", simulator_equity="125290", exposure="0.55",
                previous="1", bills="0.45", deferred=0, nav_history=[120000, 124000, 125000],
                controls=dict(fast=False, slow=False, recovering=False, owned=True, divergence=False),
                observation=dict(damaged_breadth=.89, green_breadth=.1, recent_r20=-.05,
                                 spy_r20=.01, stops20=2, shadow_drawdown=-.12, shadow_r20=-.06),
                entries=[dict(slot=1, symbol="<script>", intended="6200")],
                holdings=[dict(slot=2, symbol="ABC", close="31", shares="100", age=31, exit_reason="stop")],
                capture="a"*64, plan_digest="b"*64)


def test_snapshot_is_static_escaped_and_separates_account_from_shadow():
    html, ok = render(DAY, json.dumps(sample()))
    assert ok and "Portfolio impairment" in html and "55%" in html
    assert "<b>Caesar’s Palace</b>" in html and "Wealth Core holdings" in html
    assert "As of 08 Dec 2026" in html and "RC1 / SHADOW" not in html
    assert "$125,000.00" in html and "$125,290.00" in html
    assert "Simulation only" in html and "ABC" in html and "stop" in html
    assert "<script" not in html and "&lt;script&gt;" in html
    assert "default-src 'none'" in html and "<form" not in html


def test_slots_match_mobile_for_entries_exits_and_holdings():
    snapshot = sample()
    snapshot["entries"][0]["slot"] = 0
    snapshot["holdings"][0]["slot"] = 19
    html, ok = render(DAY, json.dumps(snapshot))
    assert ok and html.count("<td>20</td>") == 2 and html.count("<td>01</td>") == 1
    for value in (-1, 20, True, "2"):
        snapshot["holdings"][0]["slot"] = value
        assert not render(DAY, json.dumps(snapshot))[1]


@pytest.mark.parametrize("change", [
    {"mode": "paper"}, {"session": "2026-12-07"}, {"opening": str(DAY)},
    {"bills": "0"}, {"status": "blocked", "reason": "<script>"}, {"controls": {}},
    {"shadow_nav": "NaN"}, {"nav_history": []}, {"nav_history": [0, "Infinity"]},
])
def test_reject_other_days_mixed_accounts_and_incomplete_data(change):
    html, ok = render(DAY, json.dumps(sample() | change))
    assert not ok and "Snapshot unavailable" in html
    assert "ABC" not in html and "<script" not in html


def test_screen_and_chart_use_the_same_local_theme():
    html, ok = render(DAY, json.dumps(sample()))
    assert ok and "var(--rule)" in html and "currentColor" in html
    assert "#" not in html.split("<svg")[1].split("</svg>")[0]
    assert 'name="viewport"' in html and "overflow-x:auto" in html
    assert "url(" not in html and "@import" not in html


def test_reader_failure_never_shows_holdings():
    html, ok = render(DAY, "")
    assert not ok and "Snapshot unavailable" in html
