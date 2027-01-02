"""Exercise every sealed order over a separate, fragmented in-memory connection."""
from collections import Counter
import ssl
from types import SimpleNamespace

import pytest

from aegis_ira import broker, order_wire
from aegis_sender import connection, portfolio
from test_ira_fixed_sale import fixed
from test_ira_paired_dispatch import paired
from test_ira_sender_connection import Stream, _exact
import test_ira_sender_opening as formation
import test_ira_sender_rotation as rotation


def server(r, monkeypatch):
    """Use the existing account simulator only after checking the incoming retail request."""
    opened = []

    class Memory(Stream):
        def __init__(self, client):
            super().__init__()
            self.client = client
            self.command = None
            self.reply = b""

        def sendall(self, data):
            assert not self.writes
            super().sendall(data)
            self.command = cmd = r.command
            method = data.split(b" ", 1)[0].decode("ascii")
            if method == "GET":
                request = method, "/v2/orders:by_client_order_id?client_order_id=" + broker.client_id(cmd), None
            else:
                assert method == "POST"
                request = method, "/v2/orders", broker.payload(cmd)
            _exact(self, request)
            assert data == connection._packet(*request)
            # Resolve the exchange at delivery time, including injected interruptions.
            response = r.exchange(order_wire._request(cmd, method))
            if type(response) is order_wire.Absent:
                self.client.simulation = response
            else:
                assert type(response) is order_wire.Reply and response.fee is None
                self.client.simulation = response.accrual
                self.reply = response.http

    def connect(client):
        assert (client.host, client.port, client.auto_open) == ("api.alpaca.markets", 443, 0)
        assert client._context.check_hostname and client._context.verify_mode == ssl.CERT_REQUIRED
        assert client.sock is None
        client.sock = Memory(client)
        opened.append(client.sock)

    monkeypatch.setattr(connection._Client, "connect", connect)
    return opened


def _exercise(r, monkeypatch):
    # Reuse the original journal, pause, restart and cold-restore assertions verbatim.
    # Drop the old simulated peer so only the portfolio adapter can perform the exchange.
    def step(db, binding, source, expected, peer, reader, clock, **kwargs):
        return portfolio.step(db, binding, source, expected, reader, clock, **kwargs)

    adapter = SimpleNamespace(seal=portfolio.seal, seal_next=portfolio.seal_next, step=step)
    monkeypatch.setattr(formation, "opening", adapter)
    monkeypatch.setattr(rotation, "opening", adapter)
    return server(r, monkeypatch)


def _deliveries(r, opened, count):
    assert all(s.closed and not s.reply and len(s.writes) <= 1 for s in opened)
    sent = [s for s in opened if s.writes]
    assert len(sent) == 4 * count
    assert r.calls == ["GET", "POST", "GET", "GET"] * count
    posts = [s.command for s in sent if s.writes[0].startswith(b"POST ")]
    assert len(posts) == len(r.orders) == count
    assert [broker.client_id(cmd) for cmd in posts] == list(r.orders)
    assert Counter(s.command for s in sent) == {cmd: 4 for cmd in posts}
    return posts


@pytest.mark.parametrize("stocks", [19, 20])
def test_portfolio_opening_with_bill(paired, monkeypatch, stocks, disposable_database):
    opened = _exercise(paired, monkeypatch)
    formation.test_first_basket_from_anchor_through_reconnect_and_fenced_restore(
        paired, monkeypatch, stocks, disposable_database)
    orders = _deliveries(paired, opened, stocks + 1)
    assert all(cmd.side == "buy" for cmd in orders)
    assert orders[-1].symbol == "BIL" and all(cmd.symbol != "BIL" for cmd in orders[:-1])


def test_portfolio_defense_return_and_idle(fixed, monkeypatch, disposable_database):
    opened = _exercise(fixed, monkeypatch)
    rotation.test_same_sender_for_formation_defense_return_and_idle(fixed, disposable_database)
    orders = _deliveries(fixed, opened, 62)
    assert [cmd.side for cmd in orders] == ["buy"] * 20 + ["sell"] * 20 + ["buy", "sell"] + ["buy"] * 20
    assert [i for i, cmd in enumerate(orders) if cmd.symbol == "BIL"] == [40, 41]
    assert all(cmd.opening < fixed.plan.opening for cmd in orders)
