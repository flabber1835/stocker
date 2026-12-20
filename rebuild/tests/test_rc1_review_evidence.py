"""A sealed review observation has no authority to advance either journal."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import rc1_files
from stocker_batch import figi, rc1_actions, rc1_review_evidence as evidence
from stocker_batch.alpaca_data import action_window
from stocker_batch.alpaca_paper import PAPER_ORIGIN
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi import asset
from test_v3_feed import CASH, DAY, feed, listing


STAMP = datetime.combine(DAY, datetime.min.time(), timezone.utc).replace(hour=22)


def capture(root, *, clock=lambda: STAMP, **extra):
    row = listing(cusip="037833100")
    original = asset(row.ticker)
    identity, = figi.inventory([original])
    catalog = SimpleNamespace(session=DAY, entries={row.asset_id: SimpleNamespace(asset=identity)})
    source = feed()
    cash = dict(CASH, cusip=row.cusip, rate=Decimal("0.57000"))
    source._get_json.side_effect = [original | extra,
                                    dict(corporate_actions=dict(cash_dividends=[cash]), next_page_token=None)]
    bar = dict.fromkeys("ohlcv", Decimal("100.0000"))
    source.historical_rows = Mock(side_effect=lambda names, days, *args: {"XY": dict.fromkeys(days, bar)})
    evidence.collect(root, DAY, UUID(int=7), {"stock": row}, catalog, bytes(32), b"a" * 32,
                     source, start=STAMP, clock=clock)


@pytest.mark.parametrize("key", ["error", "errors"])
def test_matching_identity_with_provider_error_is_never_proof(tmp_path, key):
    with pytest.raises(PlanningRefused):
        capture(tmp_path, **{key: ""})
    assert not evidence.path(tmp_path, DAY).exists()
    capture(tmp_path)
    original, _ = evidence.read(tmp_path, DAY)
    next(iter(original.assets.values()))[key] = "partial"
    evidence.path(tmp_path, DAY).write_bytes(original.encode())
    with pytest.raises(PlanningRefused):
        evidence.read(tmp_path, DAY)


def test_observation_preserves_precision_exact_queries_and_private_backup(tmp_path):
    root, target = tmp_path / "original", tmp_path / "copy"
    root.mkdir(mode=0o700)
    capture(root)
    original, digest = evidence.read(root, DAY)
    params = evidence.query({"XY"}, *action_window(DAY, DAY))
    groups = original.get(rc1_actions.PATH, params)["corporate_actions"]
    assert str(groups["cash_dividends"][0]["rate"]) == "0.57000"
    calendar = closing_calendar(DAY)
    days = [calendar.previous_session(DAY).date(), DAY]
    rows = original.historical_rows({"XY"}, days, "raw", calendar.session_close(DAY).to_pydatetime())
    assert str(rows["XY"][DAY]["c"]) == "100.0000"
    with pytest.raises(PlanningRefused):
        original.get(rc1_actions.PATH, dict(params, symbols="OTHER"))
    with pytest.raises(PlanningRefused):
        original._get_json(PAPER_ORIGIN, "/v2/assets/594918104", {})
    inventory = rc1_files.captures(root, sealed=False)
    assert list(inventory) == [f"review-evidence/{DAY}.json"]
    rc1_files.copy_inputs(root, target, inventory)
    assert rc1_files.captures(target, sealed=True) == inventory
    assert evidence.read(target, DAY) == (original, digest)
    path = evidence.path(target, DAY)
    damaged = original.model_copy(deep=True)
    next(iter(damaged.assets.values()))["id"] = str(UUID(int=19))
    path.write_bytes(damaged.encode())
    with pytest.raises(PlanningRefused):
        evidence.read(target, DAY)
    path.write_bytes(original.encode().replace(b"100.0000", b"100.000"))
    with pytest.raises(PlanningRefused):
        evidence.read(target, DAY)


@pytest.mark.parametrize("delta", [timedelta(seconds=-1), timedelta(days=1)])
def test_reversed_or_late_collection_cannot_publish(tmp_path, delta):
    with pytest.raises(PlanningRefused):
        capture(tmp_path, clock=lambda: STAMP + delta)
    assert not evidence.path(tmp_path, DAY).exists()
