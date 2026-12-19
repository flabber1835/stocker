"""Synthetic PAPER replies and disposable journals only."""

from datetime import date, datetime, timedelta, timezone
import json
from unittest.mock import Mock, call
from uuid import UUID

import pytest

from deploy import mobile_sources as sources
from stocker_batch import execution, paper_coordination as coord, rc1_supervised
from stocker_batch.alpaca_paper import PaperClient, PaperReadBlocked
from test_rc1_approval import OPEN, journal
from test_rc1_rehearsal_actions import rehearsal
from test_rc1_supervised import setup

PAPER = UUID(int=778)
NOW = datetime(2026, 12, 9, 16, tzinfo=timezone.utc)


def test_holiday_and_early_close_use_the_exchange_session():
    friday = date(2026, 11, 27)
    early_close = datetime(2026, 11, 27, 18, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        sources._current(friday, early_close - timedelta(seconds=1), opening=False)
    sources._current(friday, early_close, opening=False)
    for opening in (True, False):
        sources._current(friday, early_close + timedelta(days=2), opening=opening)
        sources._current(date(2026, 11, 25), early_close - timedelta(days=1), opening=opening)
    next_deadline = datetime(2026, 11, 30, 14, 45, tzinfo=timezone.utc)
    sources._current(friday, next_deadline - timedelta(seconds=1), opening=True)
    with pytest.raises(sources.Stale):
        sources._current(friday, next_deadline, opening=True)


def test_account_projection_uses_two_pinned_reads_only():
    client = PaperClient("synthetic", "synthetic", PAPER)
    account = dict(id=str(PAPER), equity="1000.00", cash="10", currency="USD",
                   trading_blocked=False, account_blocked=False, private="private")
    positions = [dict(asset_id=str(UUID(int=2)), symbol="AX", qty="1.20", market_value="990", side="long")]
    client.request = Mock(side_effect=lambda path: {"/v2/account": account, "/v2/positions": positions}[path])
    assert sources.account(client, PAPER) == dict(
        equity="1000", cash="10", positions=[dict(symbol="AX", shares="1.2", value="990")])
    assert client.request.call_args_list == [call("/v2/account"), call("/v2/positions")]
    positions[0].update(qty="0.000000001", market_value="-0.00")
    assert sources.account(client, PAPER)["positions"] == [dict(symbol="AX", shares="0.000000001", value="0")]
    positions[0]["side"] = "short"
    with pytest.raises(ValueError):
        sources.account(client, PAPER)
    positions[0]["side"] = "long"
    positions.append(positions[0])
    with pytest.raises(ValueError):
        sources.account(client, PAPER)
    client.request.reset_mock()
    account["id"] = str(UUID(int=999))
    with pytest.raises(PaperReadBlocked):
        sources.account(client, PAPER)
    client.request.assert_called_once_with("/v2/account")


def test_snapshot_reads_only_an_undisputed_current_published_plan(rehearsal):
    r = rehearsal
    with r.db.transaction():
        r.db.execute("SET TRANSACTION READ ONLY")
        view = sources.plan(r.db, r.account, r.now())
        assert set(view) == {"close", "opening", "target", "holdings", "changes"}
        assert view["target"] == "1" and len(view["holdings"]) == 20
        assert str(r.account) not in json.dumps(view)
        with pytest.raises(ValueError):
            sources.plan(r.db, PAPER, r.now())
        deadline = r.now() + timedelta(days=1, minutes=10)
        assert sources.plan(r.db, r.account, deadline - timedelta(seconds=1)) == view
        with pytest.raises(sources.Stale):
            sources.plan(r.db, r.account, deadline)
    r.db.execute("UPDATE stocker_rebuild.rc1_panel SET digest='other'")
    with pytest.raises(ValueError):
        sources.plan(r.db, r.account, r.now())


@pytest.mark.parametrize("quiet", [False, True])
def test_fills_are_stable_and_only_from_verified_openings(monkeypatch, journal, quiet):
    client, digest = setup(monkeypatch, journal, quiet=quiet)
    owner = client.account_id
    with pytest.raises(ValueError):
        sources.fills(journal, owner, NOW)
    assert rc1_supervised.run(journal, client, "open", OPEN, digest, "planning")["status"] == "verified"
    journal.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=%s", (NOW,))
    with journal.transaction():
        journal.execute("SET TRANSACTION READ ONLY")
        rows = sources.fills(journal, owner, NOW)
        assert rows == sources.fills(journal, owner, NOW)
        assert str(owner) not in json.dumps(rows)
        assert len(rows) == (0 if quiet else 2)
        assert len({r["id"] for r in rows}) == len(rows)
        for row in rows:
            assert set(row) == {"id", "symbol", "day", "shares", "side"} and len(row["id"]) == 64
            assert row["day"] == str(OPEN) and row["side"] in ("buy", "sell")
        with pytest.raises(sources.Stale):
            sources.fills(journal, owner, NOW + timedelta(days=1))
        with pytest.raises(PaperReadBlocked):
            sources.fills(journal, PAPER, NOW)
    if not quiet:
        journal.execute(f"""UPDATE {execution.INTENTS} SET result=result || '{{"status":"unknown"}}'""")
        with pytest.raises(PaperReadBlocked):
            sources.fills(journal, owner, NOW)
