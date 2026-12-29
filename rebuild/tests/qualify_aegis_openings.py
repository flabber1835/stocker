"""Opt-in qualification. See docs/aegis-execution-stress.md for the four required local inputs.

The retained independent and rolling tables are order demand evidence only.
Use the auto_epoch portfolio as saved (including slots, age, bands, history and
issuer tags). Do not recalculate alpha. The tests form a new synthetic $125k
book, carry actual simulated quantities forward and use unadjusted raw opens
for fills. Prior day marks and decisions alone reach the planner. Synthetic
exchange, listing, reference, lineage and approval inputs stand in for missing
historical broker metadata. No live source, credential or strategy changes.
"""

from collections import Counter
import csv
from datetime import date
from decimal import Decimal as D
import gzip
from hashlib import file_digest, sha256
import io
import json
import os
from pathlib import Path
from uuid import UUID
import zipfile

import pytest

from stocker_batch import aegis_max, aegis_paper as engine, figi, paper_morning, testudo
from stocker_batch import execution, paper_coordination
from stocker_batch import rc1_admission as admission, rc1_issuer_reference as ref
from stocker_batch.paper_sell import exit_order_id, planned_order_key
from stocker_batch.testudo_scaling import Mark
from stocker_batch.wealth_v3 import Market
from test_rc1_approval import journal
from test_testudo_account import Offline
from test_aegis_continuation import _advance, _latest
from aegis_timing import EMPIRICAL, TimedBroker


PINS = {
    "outputs/Aegis-Max-point-in-time-evidence.zip": "d05e2249d052c911ace7546b2ca482a0e4f806549b6308f07f711fa32e0fd160",
    "outputs/Testudo-v7-reviewed-20261224.zip": "dd88abd3daf62e0025ad9c7d33f8086e0c27269abcfd7e8dfa947dcecd414069",
    "work/auto_epoch/main.jsonl.gz": "8484d8d9435f82b08de2ee470eda2b9152a8961bcb79c59f5b91ce2bee2c94ec",
    "work/auto_epoch/signals.csv": "768c8ca6941433c9fdd114e2d0a75e08eee5aa4624ff201724efda7bb552eef6",
}
SWITCH = ("2023-08-04", "2023-08-07", "2023-08-08", "2023-08-09")
BAND = ("2024-04-16", "2024-04-17", "2024-04-18", "2024-04-19")
DAYS = SWITCH + BAND
BILL = UUID(int=10**12)
INITIAL = D(125000)


def csv_rows(archive, name):
    with archive.open(name) as raw:
        return list(csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig")))


def profile(rows):
    simulated = [r for r in rows if r["status"] == "simulated"]
    counts = [(int(r["executed_sales"]), int(r["executed_buys"])) for r in simulated]
    largest = [(r["opening"], s, b) for r, (s, b) in zip(simulated, counts, strict=True) if s + b == 21]
    histogram = Counter(s + b for s, b in counts)
    assert (histogram[20], max(histogram), histogram[21]) == (31, 21, 8)
    assert ("2023-08-08", 20, 1) in largest and ("2023-08-09", 1, 20) in largest
    return dict(first=simulated[0]["opening"], last=simulated[-1]["opening"],
                status=Counter(r["status"] for r in rows),
                active=sum(s + b > 0 for s, b in counts), mixed=sum(s > 0 and b > 0 for s, b in counts),
                sales=sum(s for s, b in counts), buys=sum(b for s, b in counts),
                histogram=dict(sorted(histogram.items())), largest=largest)


@pytest.fixture(scope="module")
def source():
    root = Path(os.environ["AEGIS_RESEARCH"])
    for path, expected in PINS.items():
        with (root / path).open("rb") as raw:
            assert file_digest(raw, "sha256").hexdigest() == expected
    traces, raw_bills, main, signals = [root / name for name in PINS]
    with zipfile.ZipFile(traces) as archive:
        demand = {name: profile(csv_rows(archive, f"execution/{name}-traces.csv"))
                  for name in ("independent", "rolling")}
        fills = csv_rows(archive, "execution/independent-fills.csv")
    for series, counts in demand.items():
        print(series, counts)
    with zipfile.ZipFile(raw_bills) as archive:
        bills = {r["session"]: r for r in csv_rows(archive, "inputs/benchmark-raw.csv") if r["session"] in DAYS}
    with gzip.open(main, "rt", encoding="utf-8") as raw:
        books = {r["session"]: r for r in map(json.loads, raw) if r["session"] in DAYS}
    with signals.open(encoding="utf-8-sig") as raw:
        readings = {r["session"]: aegis_max.Reading(**{
            k: date.fromisoformat(v) if k in ("session", "next_open") else
            int(v) if k in ("voters", "affected") else v == "True" if v in ("True", "False") else float(v)
            for k, v in r.items()}) for r in csv.DictReader(raw) if r["session"] in DAYS}
    return books, readings, bills, fills


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def hydrate(item, reading, bill, parent, monkeypatch):
    day = reading.session
    portfolio = testudo.Portfolio.model_validate(item["portfolio"])
    market = Market(session=day, securities=item["close"])
    assert len(market.securities) == 20
    marks, instruments, rows = {}, {}, []
    for sid, security in sorted(market.securities.items()):
        symbol, tag = security.ticker, security.issuer_id
        mark = Mark(session=day, asset_id=UUID(int=int(sid)), symbol=symbol, raw_close=security.raw_close)
        marks[sid] = mark
        cik = tag.split(":")[1].zfill(10) if tag.startswith("SEC_CIK:") else str(8000000000 + int(sid))
        rows.append((symbol, "NYSE", cik))
        identity = figi.Identity(asset_id=mark.asset_id, ticker=symbol, exchange="NYSE")
        decision = figi.Decision(status="eligible", composite="SYN" + sid.zfill(9), share_class="TST" + sid.zfill(9),
                                 kind="Common Stock", broad="Common Stock")
        instruments[symbol] = (identity, decision, day)
    marks["BIL"] = Mark(session=day, asset_id=BILL, symbol="BIL", raw_close=D(bill["bil_close"]))
    snap = ref.Snapshot(observed=paper_morning.utcnow(), source_sha256=digest(rows), adr_sha256=None,
                        rows=tuple(rows), anchors=ref._update(rows, ()))
    monkeypatch.setattr(ref, "_now", paper_morning.utcnow)
    monkeypatch.setattr(admission, "_reference", lambda: snap)
    receipt = digest([item, bill["bil_close"], reading])
    return engine.Close(reading, portfolio, market, marks, instruments, D(item["nav"]),
                        digest([parent, receipt]), parent, receipt)


PACED = dict(delays=EMPIRICAL, first_intent=65.344, spacing=10.409, partial=True)
LAG = dict(PACED, posting=5., cash_lag=3.)
PROFILES = dict(slow=dict(LAG, latency=1.), lag=LAG, paced=PACED,
                empirical=dict(delays=EMPIRICAL), immediate={})


@pytest.mark.parametrize("days", [SWITCH, BAND])
@pytest.mark.parametrize("name", list(PROFILES))
def test_historical_series(source, monkeypatch, journal, days, name):
    books, readings, bills, fills = source
    assets = {s["ticker"]: UUID(int=int(sid)) for sid, s in books[days[0]]["close"].items()}
    assets["BIL"] = BILL
    broker = Offline(date.fromisoformat(days[1]), assets, interrupt=None)
    broker.cash, broker.history = INITIAL, {}
    mandate = engine.Mandate(broker.account_id, BILL, broker.session, date.fromisoformat(days[-1]), INITIAL, True)
    timing = TimedBroker(monkeypatch, broker)
    parent = "0" * 64
    for previous, opening in zip(days[:-1], days[1:], strict=True):
        if opening != days[1]:
            _advance(broker, monkeypatch)
        assert str(broker.session) == opening and broker.session == readings[previous].next_open
        prices = {s["ticker"]: D(books[opening]["openings"][sid])
                  for sid, s in books[previous]["close"].items()}
        prices["BIL"] = D(bills[opening]["bil_open"])
        assert not books[opening]["actions"] and not books[opening]["unavailable"]
        timing.start(prices=prices, **PROFILES[name])
        close = hydrate(books[previous], readings[previous], bills[previous], parent, monkeypatch)
        assert {m.symbol: m.asset_id for m in close.marks.values()} == assets
        parent = close.lineage
        marks = {m.symbol: m.raw_close for m in close.marks.values()}
        broker.last_equity = str(round(broker.cash + sum(q * marks[s] for s, q in broker.held.items()), 2))
        prior_cash, held = broker.cash, broker.held.copy()
        result = engine.opening(journal, timing.client, mandate, lambda _: mandate, close, "planning")
        print(name, opening, result, len(timing.posts), len(timing.calls), round(timing.elapsed, 3),
              timing.partials, timing.stale, flush=True)
        assert result["status"] == "verified" and not timing.events
        selected, key = _latest(journal, broker)
        sides = [(p["side"], p["symbol"]) for p in timing.posts]
        if opening == days[1]:
            expected = [("buy", symbol) for symbol in assets if symbol != "BIL"]
        else:
            historic = [r for r in fills if r["opening"] == opening]
            assert all(prices[r["symbol"]] == D(r["raw_open"]) for r in historic)
            expected = [(r["side"], r["symbol"]) for r in historic]
        assert Counter(sides) == Counter(expected)
        assert result["filled"] == len(timing.posts) == len(timing.proof_times)
        assert len(timing.activity) == len(expected) * (2 if timing.partial else 1)
        if timing.first_intent and sides:
            assert timing.post_times[0] >= timing.first_intent - 1e-8
            for before, after in zip(timing.proof_times[:-1], timing.post_times[1:], strict=True):
                assert after - before >= timing.spacing - 1e-8
        claims = {oid for oid, in journal.execute(f"SELECT client_order_id FROM {paper_coordination.CLAIMS}")}
        assert claims == set(broker.accepted)
        receipts = dict(journal.execute(f"SELECT client_order_id,result FROM {execution.INTENTS} "
                                        "WHERE plan_request_id=%s", (selected.saved["request_id"],)))
        assert len(receipts) == len(expected)
        cash = prior_cash
        for order in timing.posts:
            symbol = order["symbol"]
            identity = planned_order_key(broker.account_id, broker.session, f"{order['side']}:{symbol}")
            oid = order["client_order_id"]
            assert oid == exit_order_id(identity)
            receipt = receipts[oid]
            assert receipt["broker_status"] == "filled" and receipt["status"] == "reconciled"
            assert receipt["client_order_id"] == oid and receipt["plan_approval_id"] == key
            row = broker.accepted[oid]
            assert row["status"] == "filled" and D(row["filled_avg_price"]) == prices[symbol]
            delta = D(row["filled_qty"]) * (1 if order["side"] == "buy" else -1)
            held[symbol] = held.get(symbol, D(0)) + delta
            cash -= round(prices[symbol] * delta, 2)
            assert cash >= 0 and held[symbol] >= 0
        assert {s: q for s, q in held.items() if q} == broker.held and cash == broker.cash
        assert timing.elapsed < 780 and len(timing.calls) <= 512
        assert list(timing.charges.values()) == [len(timing.calls)]
