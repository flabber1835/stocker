from datetime import datetime, timedelta
from decimal import Decimal
from itertools import islice
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from stocker_batch import figi_cache, postgres, rc1_collect, rc1_import, rc1_online as online
from stocker_batch import rc1_reference as ref
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi import asset
from test_figi_cache import DAY, YES, journal, refresh
from test_rc1_evidence import contract


CAL = closing_calendar(DAY)
CLOSE = CAL.session_close(DAY).to_pydatetime()
DAYS = tuple(CAL.sessions_window(DAY, -300).date)
ROWS = [asset(f"A{n}", n) for n in range(1, 27)]


def call(row, expiry):
    symbol = row["symbol"]
    stock = dict(type="equity", amount="100", asset_id=row["id"], symbol=symbol)
    return contract() | dict(id=row["id"], underlying_asset_id=row["id"], deliverables=[stock],
                             underlying_symbol=symbol, root_symbol=symbol, expiration_date=expiry,
                             close_price_date=expiry, symbol=symbol + expiry[2:].replace("-", "") + "C00015000")


class Market:
    missing = ()
    gaps = ()
    batches = 0

    def _get_json(self, origin, path, params):
        page = dict(next_page_token=None)
        if path == "/v1/corporate-actions":
            dividends = []
            if params["start"] <= str(DAYS[-167]) <= params["end"]:
                dividends.append(dict(id=str(UUID(int=33)), symbol="A26", cusip="594918104",
                                      ex_date=str(DAYS[-167]), process_date=str(DAYS[-167])))
            return page | dict(corporate_actions=dict(cash_dividends=dividends))
        if path == "/v2/options/contracts":
            assert origin == online.alpaca_paper.PAPER_ORIGIN
            rows = ROWS[10:-1] if params.get("page_token") == "next" else ROWS[:10]
            return dict(option_contracts=[call(r, params["expiration_date"]) for r in rows],
                        next_page_token=None if "page_token" in params else "next")
        assert origin == online.alpaca_data.DATA_ORIGIN and path == "/v2/stocks/auctions"
        assert params["asof"] == "-" and params["end"] == (CLOSE + timedelta(minutes=5)).isoformat()
        daily = [dict(d=str(d), c=[dict(c="M", p=Decimal("1.1"), x="N", t=str(d) + "T20:00:00Z")])
                 for d in DAYS if str(d) >= params["start"][:10]]
        return page | dict(auctions={s: daily for s in params["symbols"].split(",") if s not in self.missing})

    def historical_rows(self, symbols, days, adjustment, close):
        self.batches += 1
        bar = dict(c=Decimal(20), o=Decimal(19), v=Decimal(60))
        return {s: {d: bar for d in days if s not in self.gaps or d != days[-10]} for s in symbols}


@pytest.fixture
def inputs(journal, monkeypatch):
    with psycopg.connect(journal) as db:
        rc1_collect.initialize(db)
    mapper = Mock(batch_size=100)
    mapper.lookup.return_value = (YES,) * len(ROWS)
    refresh(journal, DAY, lambda: ROWS, mapper)
    monkeypatch.setattr(online, "now", lambda: CLOSE + timedelta(hours=1))
    monkeypatch.setattr(ref, "sleep", lambda _: None)
    client = Mock(spec=["account", "request"])

    def get(path, *, allow_missing=False):
        if path == "/v2/assets/594918104" and allow_missing:
            return ROWS[-1]
        assert path == "/v2/assets?status=active&asset_class=us_equity"
        return ROWS

    client.request.side_effect = get
    return Market(), client


def test_replay_and_native_inspection_without_writing_a_panel(journal, tmp_path, inputs):
    source, client = inputs
    source.gaps = {"A2"}
    result = online.prepare(journal, tmp_path, DAY, *inputs)
    client.account.assert_called_once_with()
    assert result == dict(status="prepared", session=str(DAY), eligible=26, identified=26,
                          confirmed=26, qualified=25, covered=25, short=1)
    assert source.batches == 3
    assert online.prepare(journal, tmp_path, DAY) == result | dict(status="verified")
    path = tmp_path / "online-intervals.json"
    assert rc1_import.run(journal, tmp_path, DAY, path, None, online.now())["sessions"] == 300
    with psycopg.connect(journal) as db:
        assert rc1_collect.latest(db) is None and postgres.planning_journal_empty(db)
        assert all(item.since == DAY for item in figi_cache.read(db, DAY).entries.values())
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(PlanningRefused):
        online.prepare(journal, tmp_path, DAY)


@pytest.mark.parametrize("field, expected", [("missing", 0), ("gaps", 3)])
def test_coverage_before_and_after_prices(journal, tmp_path, inputs, field, expected):
    setattr(inputs[0], field, {"A1", "A2"})
    with pytest.raises(PlanningRefused) as error:
        online.prepare(journal, tmp_path, DAY, *inputs)
    assert error.value.reason == "RC1_LISTING_HISTORY_REQUIRED"
    assert inputs[0].batches == expected and not (tmp_path / "online-intervals.json").exists()


def test_second_active_inventory_must_still_match(journal, tmp_path, inputs):
    inputs[1].request.side_effect = [ROWS, ROWS[-1], ROWS[:-1]]
    with pytest.raises(PlanningRefused):
        online.prepare(journal, tmp_path, DAY, *inputs)
    assert inputs[0].batches == 3 and not (tmp_path / "online-intervals.json").exists()


def test_reject_early_wrong_day_or_foreign_files(journal, tmp_path, inputs, monkeypatch):
    for when in (CLOSE + timedelta(minutes=19), CLOSE + timedelta(days=1)):
        monkeypatch.setattr(online, "now", lambda: when)
        with pytest.raises(PlanningRefused):
            online.prepare(journal, tmp_path, DAY, *inputs)
    monkeypatch.setattr(online, "now", lambda: CLOSE + timedelta(minutes=22))
    (tmp_path / ".online-session").write_text("2026-11-20")
    with pytest.raises(PlanningRefused):
        online.prepare(journal, tmp_path, DAY, *inputs)
    inputs[1].account.assert_not_called()


def test_no_capture_after_a_panel(journal, tmp_path, inputs):
    online.prepare(journal, tmp_path, DAY, *inputs)
    args = journal, tmp_path, DAY, tmp_path / "online-intervals.json"
    digest = rc1_import.run(*args, None, online.now())["panel"]
    assert rc1_import.run(*args, digest, online.now())["status"] == "collected"
    with pytest.raises(PlanningRefused):
        online.prepare(journal, tmp_path, DAY, *inputs)


@pytest.mark.parametrize("bad", [dict(items=[1]), dict(items=[], next_page_token="b"),
                                 dict(items=[1], next_page_token="a"), dict(items={}, next_page_token=None)])
def test_incomplete_pages(tmp_path, bad):
    source = Mock()
    source._get_json.side_effect = [dict(items=[1], next_page_token="a"), bad]
    reader = ref.Reader(tmp_path, DAY, source, None)
    with pytest.raises(PlanningRefused):
        list(islice(reader.pages("origin", "path", {}, "items", list), 3))


def test_checksum_failure_never_refetches(tmp_path):
    source = Mock()
    source._get_json.return_value = dict(items=[1], next_page_token=None)
    reader = ref.Reader(tmp_path, DAY, source, None)
    reader.read("origin", "path", {})
    assert reader.read("origin", "path", {}) == source._get_json.return_value
    path, = tmp_path.glob("ref-*.gz")
    path.write_bytes(b"x" * 32 + path.read_bytes()[32:])
    with pytest.raises(PlanningRefused):
        reader.read("origin", "path", {})
    assert source._get_json.call_count == 1


@pytest.mark.parametrize("first, offset", [("2025-10-08", "-04:00"), ("2026-02-03", "-05:00")])
def test_auction_request_starts_at_market_midnight_and_rejects_spillover(tmp_path, first, offset):
    session = datetime.fromisoformat(first).date()
    source = Mock()
    auctions = {"A": [dict(d=str(session - timedelta(days=1)))]}
    source._get_json.return_value = dict(auctions=auctions, next_page_token=None)
    reader = ref.Reader(tmp_path, DAY, source, None)
    with pytest.raises(PlanningRefused):
        ref.confirmed(reader, (session, DAY), {"A": None}, {"A": session}, CLOSE)
    assert source._get_json.call_args.args[2]["start"] == first + "T00:00:00" + offset
    assert not list(tmp_path.iterdir())
