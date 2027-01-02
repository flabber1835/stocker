"""Exercise actual order request bytes with synthetic replies and disposable PostgreSQL only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from email.parser import BytesParser
import json
import socket
from unittest.mock import ANY
from uuid import UUID

import psycopg
import pytest

from aegis_ira import broker, checkpoint, dispatch, execution as ex, order_wire as wire, reentry, uncertain
from stocker_batch.postgres import canonical_json
from test_ira_broker import LEG, WIRE
from test_ira_capital import formation
from test_ira_checkpoint import MARKET, Objects, Pins
import test_ira_defensive as defense
from test_ira_dispatch import snapshot
from test_ira_execution import BINDING as OLD, EVIDENCE, NOW, PLAN, Fixture, replay
from test_ira_reentry import BILL, NUMBER, forbidden
from test_ira_roundtrip import NAMES, STOCKS, Rotation, mandate


BINDING = OLD.model_copy(update={"order_protocol": "simulated-http-v1"})


@pytest.fixture
def db(disposable_database):
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        ex.initialize(conn, BINDING)
        dispatch.begin(conn, BINDING, PLAN, EVIDENCE, NOW)
        yield conn


@pytest.fixture
def account(disposable_database, disposable_databases, monkeypatch):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        yield Rotation(conn, disposable_databases, order_protocol=BINDING.order_protocol)


ABSENT = wire.Absent(BINDING.account, broker.client_id(LEG))
FREE = wire.Fee(order=UUID(WIRE["id"]), quantity=D("54.99"), amount=D(0))


def response(body):
    return (b"HTTP/1.1 200 OK\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: "
            + str(len(body)).encode() + b"\r\n\r\n" + body)


SUCCESS = wire.Reply(response(canonical_json(WIRE)), FREE)


def parse(request):
    head, body = request.split(b"\r\n\r\n", 1)
    line, raw = head.split(b"\r\n", 1)
    method, path, version = line.decode("ascii").split()
    fields = BytesParser().parsebytes(raw)
    assert version == "HTTP/1.1" and len(fields) == len(set(k.lower() for k in fields.keys()))
    expected = {"host": "orders.invalid", "accept-encoding": "identity", "connection": "close",
                "apca-api-key-id": "simulation-only", "apca-api-secret-key": "simulation-only",
                "accept": "application/json"}
    if method == "POST":
        assert path == "/v2/orders"
        expected.update({"content-length": str(len(body)), "content-type": "application/json"})
        order = json.loads(body)
        assert order["time_in_force"] == "day" and order["type"] == "market"
        assert order["extended_hours"] is False and order["side"] in ("buy", "sell")
        size = "notional" if order["side"] == "buy" else "qty"
        assert set(order) == {"symbol", "client_order_id", "time_in_force", "type", "extended_hours", "side", size}
        assert type(order[size]) is str and D(order[size]) > 0
        assert order[size] == format(D(order[size]), ".2f" if size == "notional" else ".9f")
    else:
        assert method == "GET" and not body
    assert {k.lower(): v for k, v in fields.items()} == expected
    return method, path, body or None


class Script:
    def __init__(self, *replies):
        self.requests = []
        self.replies = iter(replies)
        self.peer = wire.SimulatedOrders(BINDING.account, self.exchange)

    def exchange(self, raw):
        self.requests.append(raw)
        item = next(self.replies, None)
        if item in (TimeoutError, KeyboardInterrupt):
            raise item
        return item

    def methods(self):
        frames = [parse(request) for request in self.requests]
        for method, path, body in frames:
            if method == "GET":
                assert path == "/v2/orders:by_client_order_id?client_order_id=" + WIRE["client_order_id"]
            else:
                assert body == broker.payload(LEG)
        return [method for method, _, _ in frames]

    def step(self, db, *, read=snapshot, clock=lambda: NOW):
        return dispatch.step(db, BINDING, PLAN, self.peer, read, clock)


def test_simulator_has_no_network_keys_or_legacy_order_path(db, monkeypatch):
    unexpected = []
    for name in ("socket", "getaddrinfo", "create_connection"):
        monkeypatch.setattr(socket, name, lambda *a, **k: unexpected.append((a, k)))
    monkeypatch.setenv("APCA_API_KEY_ID", "unused-test-value")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "unused-test-value")
    with pytest.raises(PermissionError):
        broker.live()
    encoder = wire._Encoder()
    assert encoder.sock is None and not encoder.auto_open
    with pytest.raises(PermissionError):
        encoder.connect()
    s = Script(ABSENT, SUCCESS)
    with pytest.raises(ValueError):
        ex.run(db, BINDING, PLAN, EVIDENCE, NOW, s.peer)
    with pytest.raises(ValueError):
        ex.cancel(db, BINDING, LEG, s.peer)
    with pytest.raises(ValueError):
        dispatch.step(db, BINDING, PLAN, replace(s.peer, account=UUID(int=33)), snapshot, lambda: NOW)
    for method in ("POST", "DELETE", "PATCH"):
        with pytest.raises(ValueError):
            s.peer._read(LEG, method)
    with pytest.raises(ValueError):
        s.peer._read(LEG, "POST", before_post=lambda: None)
    with pytest.raises(ValueError):
        s.peer._read(replace(LEG, account=UUID(int=33)), "GET")
    assert not s.requests
    assert s.step(db) == "filled"
    assert s.methods() == ["GET", "POST"] and not unexpected


@pytest.mark.parametrize("negative", [
    wire.Reply(b"HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}"),
    wire.Reply(b"HTTP/1.1 302 Found\r\nLocation: https://elsewhere.invalid/\r\n\r\n"),
    wire.Reply(b"HTTP/1.1 401 Unauthorized\r\n\r\n"), wire.Reply(b"HTTP/1.1 429 Too Many Requests\r\n\r\n"),
    wire.Reply(b"HTTP/1.1 503 Unavailable\r\n\r\n"), (404, b"{}"), TimeoutError,
    replace(ABSENT, client=ANY), replace(ABSENT, account=ANY), replace(ABSENT, client="other"), replace(ABSENT, account=UUID(int=12)),
])
def test_no_http_error_or_unrelated_miss_allows_submission(db, negative):
    s = Script(negative, SUCCESS)
    assert s.step(db, read=lambda: pytest.fail("ambiguous lookup")) == "unavailable"
    assert s.methods() == ["GET"] and ex.status(db, BINDING, LEG) == "ready"


def test_existing_order_before_marker_stops(db, disposable_databases):
    s = Script(SUCCESS)
    assert s.step(db) == "conflict" and ex.halted(db, BINDING) == "unexpected_order"
    assert s.methods() == ["GET"]
    replay(db, disposable_databases, binding=BINDING)


@pytest.mark.parametrize("lost", [
    TimeoutError, KeyboardInterrupt, ABSENT, wire.Reply(b"HTTP/1.1 403 Forbidden\r\n\r\n"),
    wire.Reply(b"HTTP/1.1 422 Unprocessable Entity\r\n\r\nduplicate"),
    wire.Reply(b"HTTP/1.1 500 Server Error\r\n\r\n"), wire.Reply(b""),
])
def test_ambiguous_post_restart_and_late_fill_only_look_up(db, disposable_database, disposable_databases, lost):
    s = Script(ABSENT, lost)
    if lost is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            s.step(db)
    else:
        assert s.step(db) == "unknown" and ex.halted(db, BINDING) == "lost_receipt"
    assert s.methods() == ["GET", "POST"] and ex.status(db, BINDING, LEG) == "unknown"
    def erase_attempt(data):
        next(item for item in data["delivery"] if item["attempted"]).pop("attempted_at")

    replay(db, disposable_databases, erase_attempt, binding=BINDING)
    fresh = Script(ABSENT, SUCCESS)
    with psycopg.connect(disposable_database, autocommit=True) as other:
        def forbidden():
            pytest.fail("must not reach sibling")
        assert fresh.step(other, read=forbidden) == "unknown"
        assert fresh.step(other, read=forbidden) == "filled"
        assert fresh.step(other, read=forbidden) == "held"
        assert ex.halted(other, BINDING) == "lost_receipt"
        assert ex.status(other, BINDING, LEG) == "filled"
        assert fresh.methods() == ["GET", "GET"]
        replay(other, disposable_databases, binding=BINDING)


def portfolio_peer(account_id, handler, requests, *, sale_fees=None):
    def endpoint(raw):
        requests.append(raw)
        method, path, body = parse(raw)
        status, data = handler(method, path, body)
        if status == 404:
            assert method == "GET" and data == b"{}"  # Only from this known in-process fixture.
            return wire.Absent(account_id, path.split("=")[1])
        assert status == 200
        row = json.loads(data)
        quantity = D(row["filled_qty"])
        key = UUID(row["id"])
        amount = sale_fees.get(key) if row["side"] == "sell" and sale_fees is not None else D(0)
        fee = wire.Fee(order=key, quantity=quantity, amount=amount) if quantity and amount is not None else None
        return wire.Reply(response(data), fee)

    return wire.SimulatedOrders(account_id, endpoint)


def test_compound_formation_defense_and_return_through_http(account):
    r = account
    requests = []
    for opening, stages, assets in (
        (0, (("buy", 20),), STOCKS),
        (1, (("sell", 20), ("buy", 1)), {"BIL"}),
        (2, (("sell", 1), ("buy", 20)), STOCKS),
    ):
        r.opening(opening)
        r.peer = portfolio_peer(r.binding.account, r.wire, requests)
        for side, count in stages:
            r.stage(side, count)
        r.confirmed(assets, sum(n for _, n in stages))
    r._checkpoint()
    posts = [json.loads(body) for method, _, body in map(parse, requests) if method == "POST"]
    assert len(requests) == 248 and len(posts) == len({p["client_order_id"] for p in posts}) == 62
    assert [p["side"] for p in posts if p["symbol"] == "BIL"] == ["buy", "sell"]
    assert posts[20]["qty"] == "59.513800000" and posts[40]["notional"] == "124999.00"


class HTTPDefense(defense.Defensive):
    def prepare(self, *args, **kwargs):
        inventory = super().prepare(*args, **kwargs)
        self.peer = portfolio_peer(self.binding.account, self.wire, self.frames, sale_fees=self.sale_fees)
        return inventory


@pytest.mark.parametrize("target,price,fee", [
    ("0.55", 98, "0"), ("0.55", 100, ".01"), ("0", 95, "0"), ("0", 95, None),
])
def test_http_defense_uses_only_confirmed_proceeds(disposable_database, disposable_databases, monkeypatch,
                                                    target, price, fee):
    monkeypatch.setattr(mandate, "NAMES", NAMES)
    with psycopg.connect(disposable_database, autocommit=True) as conn:
        r = HTTPDefense(conn, disposable_databases, order_protocol=BINDING.order_protocol)
        r.frames = []
        if fee is None:
            sales = defense._prepare(r, target)
            defense._sale(r, sales[0], D(price), None)
            assert ex.status(conn, r.binding, sales[0]) == "unknown"
            assert len(r.orders) == 21 and ex.lookup(conn, r.binding, r.plan) == sales
            with defense._cold(r) as (cold, _):
                assert ex.status(cold, r.binding, sales[0]) == "unknown"
            return
        sales, buy = defense.claim_bill(r, target=target, price=D(price), fee=D(fee))
        assert buy.size < r.plan.lines[-1].buy - 1
        defense._finish(r, buy)
        posts = [json.loads(body) for method, _, body in map(parse, r.frames) if method == "POST"]
        assert len(posts) == 41 and posts[-1]["symbol"] == "BIL"
        assert posts[-1]["notional"] == format(buy.size, ".2f")
        assert [D(p["qty"]) for p in posts[20:-1]] == [sale.size for sale in sales]
        assert r.cash == 1 and set(r.positions) == ({"BIL"} if target == "0" else STOCKS | {"BIL"})
        with defense._cold(r) as (cold, _):
            assert ex.lookup(cold, r.binding, r.plan) == sales + (buy,)


@pytest.mark.parametrize("fault", [
    "truncated", "extra", "duplicate_length", "encoding", "chunked", "content_type", "folded",
    "bare_lf", "no_size", "too_large", "too_many_headers", "duplicate_status", "wrong_amount", "other_account",
    "early_update", "past_expiry", "external",
])
def test_malformed_success_prevents_next_order(db, fault):
    raw = SUCCESS.http
    broken = {
        "truncated": raw[:-1], "extra": raw + b"x",
        "duplicate_length": raw.replace(b"OK\r\n", b"OK\r\ncontent-length: 1\r\n"),
        "encoding": raw.replace(b"OK\r\n", b"OK\r\nContent-Encoding: gzip\r\n"),
        "chunked": raw.replace(b"OK\r\n", b"OK\r\nTransfer-Encoding: chunked\r\n"),
        "content_type": raw.replace(b"application/json", b"text/html"),
        "folded": raw.replace(b"OK\r\n", b"OK\r\n ignored\r\n"),
        "bare_lf": raw.replace(b"OK\r\n", b"OK\r\nX: a\nb\r\n"),
        "no_size": raw.replace(b"Content-Length", b"X-Size"),
        "too_large": response(canonical_json(WIRE).ljust(65537)),
        "too_many_headers": raw.replace(b"OK\r\n", b"OK\r\nX: " + b"x"*8192 + b"\r\n"),
        "duplicate_status": response(canonical_json(WIRE)[:-1] + b',"status":"filled"}'),
        "wrong_amount": response(canonical_json(dict(WIRE, notional="5498.99"))),
        "other_account": response(canonical_json(dict(WIRE, account_id=str(UUID(int=7))))),
        "early_update": response(canonical_json(dict(WIRE, updated_at=(NOW - timedelta(microseconds=1)).isoformat()))),
        "past_expiry": response(canonical_json(dict(WIRE, expires_at=(NOW - timedelta(seconds=1)).isoformat()))),
        "external": response(canonical_json(dict(WIRE, origin="external"))),
    }[fault]
    s = Script(ABSENT, wire.Reply(broken, FREE))
    assert s.step(db) == "conflict" and ex.halted(db, BINDING) == "invalid_order"
    assert s.methods() == ["GET", "POST"] and ex.status(db, BINDING, LEG) == "unknown"
    assert ex.status(db, BINDING, ex.lookup(db, BINDING, PLAN)[1]) == "ready"


@pytest.mark.parametrize("change", [
    {"order": UUID(int=42)}, {"quantity": D("1")}, {"amount": D("0.01")}, {"amount": D("-0.01")},
])
def test_inconsistent_purchase_fee_never_releases_sibling(db, change):
    s = Script(ABSENT, replace(SUCCESS, fee=FREE.model_copy(update=change)))
    assert s.step(db) == "conflict" and ex.halted(db, BINDING) == "invalid_order"
    assert s.methods() == ["GET", "POST"]


def test_no_implicit_free_purchase_or_duplicate_post(db, disposable_databases):
    s = Script(ABSENT, replace(SUCCESS, fee=None), SUCCESS)
    assert s.step(db) == "unknown"
    assert ex._delivery(db, LEG).seen.fee is None
    with pytest.raises(ValueError):
        dispatch.step(db, BINDING, PLAN, Fixture().adapter, snapshot, lambda: NOW)
    with pytest.raises(ValueError):
        ex.reconcile(db, BINDING, LEG, canonical_json(WIRE))
    with pytest.raises(ValueError):
        dispatch.step(db, OLD, PLAN, s.peer, snapshot, lambda: NOW)
    replay(db, disposable_databases, lambda data: data["binding"].pop("order_protocol"), binding=BINDING)
    assert s.step(db) == "filled"
    assert s.methods() == ["GET", "POST", "GET"]
    replay(db, disposable_databases, binding=BINDING)


@pytest.fixture
def selling(account):
    account.opening(0)
    account.peer = portfolio_peer(account.binding.account, account.wire, [])
    account.stage("buy", 20)
    account.opening(1)
    sale = account.claim()[0]
    row = dict(json.loads(broker.payload(sale)), id=str(account.order_id(sale.asset)),
               asset_id=str(sale.asset), asset_class="us_equity", status="filled", order_class="simple",
               filled_qty=str(sale.size), filled_avg_price="100", filled_at=account.now.isoformat())
    return account, sale, row


def test_no_sale_credit_without_cumulative_fee(selling):
    account, sale, row = selling
    body = response(canonical_json(row))
    s = Script(wire.Absent(sale.account, broker.client_id(sale)), wire.Reply(body),
               wire.Reply(body, wire.Fee(order=UUID(row["id"]), quantity=sale.size, amount=D("0.01"))))
    account.peer = s.peer
    assert account.step(account.cutoff) == "unknown"
    assert ex._delivery(account.db, sale).seen.fee is None
    assert account.step(account.cutoff) == "filled"
    assert ex._delivery(account.db, sale).seen.fee == D("0.01")
    assert [parse(raw)[0] for raw in s.requests] == ["GET", "POST", "GET"]


def test_larger_fill_cannot_erase_untimed_sale_fee(selling, disposable_databases):
    r, sale, row = selling
    partial = dict(row, status="partially_filled", filled_qty="30", filled_at=None)
    known = wire.Fee(order=UUID(row["id"]), quantity=D(30), amount=D(".20"))
    zero = wire.Fee(order=known.order, quantity=sale.size, amount=D(0))
    full = response(canonical_json(row))
    s = Script(wire.Absent(sale.account, broker.client_id(sale)), wire.Reply(response(canonical_json(partial)), known),
               wire.Reply(full), wire.Reply(full, zero))
    r.peer = s.peer
    assert r.step(r.cutoff) == "pending" and ex._delivery(r.db, sale).seen.fee == known.amount
    for _ in range(2):
        assert r.step(r.cutoff) == "conflict"
        assert ex.halted(r.db, r.binding) == "conflict"
        assert ex._delivery(r.db, sale).seen.fee == known.amount
        assert ex.status(r.db, r.binding, sale) == "unknown"
        replay(r.db, disposable_databases, binding=r.binding)
    assert [parse(raw)[0] for raw in s.requests] == ["GET", "POST", "GET", "GET"]


def test_restore_cannot_erase_previous_fee_while_waiting_for_final_time(selling, disposable_databases):
    r, sale, row = selling
    partial = dict(row, status="partially_filled", filled_qty="30")
    fee = wire.Fee(order=UUID(row["id"]), quantity=D(30), amount=D(".20"))
    full = dict(row, filled_at=None)
    s = Script(wire.Absent(sale.account, broker.client_id(sale)), wire.Reply(response(canonical_json(partial)), fee),
               wire.Reply(response(canonical_json(full)), fee.model_copy(update={"quantity": sale.size})))
    r.peer = s.peer
    assert r.step(r.cutoff) == "partial"
    assert r.step(r.cutoff) == "unknown"
    assert ex.status(r.db, r.binding, sale) == "partial"
    for value in (None, "0.19"):
        def alter(data):
            record = next(item for item in data["delivery"] if item["request"] == sale.request)
            record["seen"]["fee"] = value
        replay(r.db, disposable_databases, alter, binding=r.binding)


@pytest.mark.parametrize("case", ["expired", "lost_proof", "invalid_proof", "changed_command"])
def test_final_proof_after_http_encoding(db, monkeypatch, case):
    s = Script(ABSENT, SUCCESS)
    built = False
    encode = wire._request

    def timed(command, method):
        nonlocal built
        raw = encode(command, method)
        built = method == "POST"
        return raw

    def lost(*args):
        assert built
        if case == "invalid_proof":
            raise ValueError("irrelevant private detail")
        raise RuntimeError("lost transaction")

    monkeypatch.setattr(wire, "_request", timed)
    if case == "expired":
        assert s.step(db, clock=lambda: NOW + timedelta(seconds=3) if built else NOW) == "held"
        assert built and ex.halted(db, BINDING) == "stage_evidence"
    elif case in ("lost_proof", "invalid_proof"):
        monkeypatch.setattr(dispatch, "_send_proof", lost)
        with pytest.raises(RuntimeError, match="lost transaction|send transaction no longer verified"):
            s.step(db)
        assert ex.halted(db, BINDING) is None
    else:
        read = wire.SimulatedOrders._read

        def substitute(peer, intent, method, **kwargs):
            changed = replace(intent, size=D("5")) if method == "POST" else intent
            return read(peer, changed, method, **kwargs)

        monkeypatch.setattr(wire.SimulatedOrders, "_read", substitute)
        assert s.step(db) == "unknown"
    assert s.methods() == ["GET"] and ex.status(db, BINDING, LEG) == "unknown"


def test_manual_stop_before_marker_prevents_http_post(db, disposable_database):
    s = Script(ABSENT, SUCCESS)

    def stop():
        with psycopg.connect(disposable_database, autocommit=True) as other:
            ex.halt(other, BINDING)
        return snapshot()

    assert s.step(db, read=stop) == "held" and ex.halted(db, BINDING) == "manual"
    assert s.methods() == ["GET"] and ex.status(db, BINDING, LEG) == "ready"


def test_lost_final_buy_never_inherits_legacy_fee_assumption(disposable_database, disposable_databases):
    original, plan, evidence = formation()
    binding = original.model_copy(update={"order_protocol": BINDING.order_protocol})
    requests, simulated = [], Fixture()
    peer = portfolio_peer(binding.account, simulated, requests)

    def lost(order):
        raise TimeoutError

    with (psycopg.connect(disposable_database, autocommit=True) as active,
          psycopg.connect(disposable_databases(), autocommit=True) as restored):
        for conn in (active, restored):
            ex.initialize(conn, binding)
        _, last = dispatch.begin(active, binding, plan, evidence, NOW)
        assert dispatch.step(active, binding, plan, peer, lambda: evidence, lambda: NOW) == "filled"
        simulated.failure = lost
        reading = snapshot(1, plan_hash=evidence.plan_hash, approved_cap=binding.capital)
        assert dispatch.step(active, binding, plan, peer, lambda: reading, lambda: NOW) == "unknown"
        image = ex.capture(active, binding)
        stores = dict(objects=Objects(), pins=Pins())
        anchor = checkpoint.publish(active, restored, binding, MARKET, expected=None, **stores)
        source = reentry.Source(MARKET, anchor, number=NUMBER, bill=BILL, **stores)
        assert uncertain.compare_restore(active, restored, binding, plan, source, forbidden, forbidden) == "held"
        for conn in (active, restored):
            assert ex.halted(conn, binding) == "lost_receipt"
            assert ex.status(conn, binding, last) == "unknown"
            assert ex.capture(conn, binding) == image
        assert [parse(raw)[0] for raw in requests] == ["GET", "POST", "GET", "POST"]
