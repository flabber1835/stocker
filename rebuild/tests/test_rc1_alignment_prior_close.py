"""Opening attribution must never reuse a prior close as a traded open."""

from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

from psycopg.types.json import Jsonb
import pytest

from stocker_batch import rc1_alignment as alignment, rc1_collect, rc1_daily, rc1_preview
from stocker_batch.rc1_alignment_values import Incomplete
from test_rc1_alignment import captured_prices, sample
from test_rc1_approval import CLOSE, OPEN
from test_rc1_paper_state import planning


def test_resize_requires_rehearsed_open_and_pinned_close(monkeypatch, planning):
    account = sample(price="85", before={"A": "10"}, earlier="150").account
    account = account.model_copy(update={"price_session": CLOSE})
    paper, shadow = MagicMock(), UUID(int=12)
    paper.execute.return_value.fetchone.return_value = ("key", True, None)
    tag = dict(source="prior-close-v1", session=str(CLOSE), capture=b"capture".hex())
    proposal = dict(account=account.model_dump(mode="json"), session=str(OPEN), valuation=tag,
                    request_id="a" * 64, plan_digest="b" * 64, exposure="1", legs=[])
    reviewed = rc1_preview._compile(proposal, bind_account=False)
    selected = rc1_preview.supervised(reviewed.saved, CLOSE)
    monkeypatch.setattr(alignment.rc1_approval, "load", lambda *args: selected)
    monkeypatch.setattr(alignment.rc1_resolution, "closing", lambda *args: (account.cash, account.balances))
    monkeypatch.setattr(alignment.disputes, "held", lambda *args: False)
    monkeypatch.setattr(alignment.v3_cycle, "approved", lambda *args: dict(
        source="historical", action_account=str(shadow), action_tickers={"asset": "A"},
        close_session=str(CLOSE), target_core_exposure="1", resize_snapshot="frozen", shadow_book=dict(holdings=[])))

    def opening():
        return alignment._opening(paper, planning, account.account, OPEN, CLOSE, None, {})

    with pytest.raises(Incomplete, match="OPENING_MARKS_MISSING"):
        opening()
    del proposal["valuation"]
    with pytest.raises(Incomplete, match="PUBLICATION_MISMATCH"):
        opening()
    proposal["valuation"] = tag
    planning.execute("""INSERT INTO stocker_rebuild.rc1_rehearsal
                        (session, account, review, request_id, plan_digest, quotes) VALUES (%s,%s,%s,%s,%s,%s)""",
                     (OPEN, shadow, b"review", "a" * 64, "b" * 64, Jsonb({"asset": "100", "BIL": "100"})))
    captured_prices(monkeypatch, planning)
    eligible = {account.assets["A"]: SimpleNamespace(asset=SimpleNamespace(ticker="A"))}
    monkeypatch.setattr(rc1_collect, "inventory", lambda *args: (None, eligible))
    read = rc1_daily.verify_day
    actions = SimpleNamespace(groups={})
    monkeypatch.setattr(rc1_daily, "verify_day", lambda *a, **kw: (read(*a, **kw)[0], actions))
    planning.read_only = True
    result, evidence, _ = opening()
    assert evidence["price_source"] == "rehearsal" and result.prices["A"] == D(100)
    assert alignment.measure(result, None)[0]["stocks"]["usd"]["achieved"] == "1000"
    actions.groups["forward_splits"] = [dict(symbol="A", ex_date=str(OPEN), old_rate="1", new_rate="2")]
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        opening()
    actions.groups.clear()
    event = dict(symbol="OTHER", process_date="2026-12-16")
    actions.groups["stock_dividends"] = [event]
    assert opening()[1]["price_source"] == "rehearsal"
    event["symbol"] = "A"
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        opening()
    actions.groups.clear()
    eligible.clear()
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        opening()
    planning.read_only = False
    planning.execute("UPDATE stocker_rebuild.rc1_publication SET capture=%s", (bytes(32),))
    with pytest.raises(Incomplete, match="PUBLICATION_MISMATCH"):
        opening()


def test_inherited_migration_exit_needs_same_asset_and_traded_open(monkeypatch, tmp_path):
    account = sample(price="85", before={"A": "10"}, earlier="150").account
    account = account.model_copy(update={"migration": MagicMock(), "price_session": CLOSE})
    old = dict(symbol="A", shares="10", retain="0", asset_id=str(account.assets["A"]))
    migration = dict(account=dict(price_session=str(CLOSE)), legs=[old], request_id="request", plan_digest="plan",
                     valuation=dict(source="prior-close-v1", session=str(CLOSE), capture="c" * 64))
    db, shadow = MagicMock(), UUID(int=12)
    db.execute.return_value.fetchone.return_value = (shadow, "request", "plan", {"BIL": "91"}, bytes(32))
    listing = SimpleNamespace(asset=SimpleNamespace(ticker="A"))
    eligible = {account.assets["A"]: listing}
    quotes = {name: SimpleNamespace(raw_open=D(price), bars=[SimpleNamespace(volume=100)])
              for name, price in (("A", 102), ("BIL", 91))}
    monkeypatch.setenv("STOCKER_RC1_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(rc1_daily, "verify_day", lambda *a, **kw: (
        SimpleNamespace(equities=quotes), SimpleNamespace(groups={})))
    monkeypatch.setattr(rc1_collect, "inventory", lambda conn, day: (None, eligible if day == OPEN else {}))

    def prices():
        return alignment._prices(db, account, dict(action_tickers={}, resize_snapshot="frozen"), migration, shadow)

    assert prices() == ({"A": D(102), "BIL": D(91)}, "rehearsal")
    eligible.clear()
    eligible[UUID(int=99)] = listing
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        prices()
    eligible[account.assets["A"]] = listing
    listing.asset.ticker = "Z"
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        prices()
    listing.asset.ticker = "A"
    quotes["A"].bars[-1].volume = 0
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        prices()
    del quotes["A"]
    with pytest.raises(Incomplete, match="OPENING_MARKS_UNPROVEN"):
        prices()
