"""Exercise the two funding guests with dummy private data and no transport."""
import json
import sys
from decimal import Decimal

import pytest

from aegis_funding import funding_entry
from aegis_ira import entry, funding, sizing
from test_ira_entry import modules, packet


ONLINE = ("observer.py", "session.py", "evidence.py", "funding.py")
OFFLINE = ("sizing.py",)
OWNER = {"cash": "7001.23"}
HEADER = dict(owner=OWNER, provider={"key": "private-test-only"}, expected="00001000")


@pytest.fixture(autouse=True)
def guest(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setitem(sys.modules, "__main__", entry)


def message(names, header, extra=b"", body=b'{"deadline":1}'):
    return packet(header, modules(*names), len(body).to_bytes(4) + body + extra)


@pytest.mark.parametrize("online", [True, False])
def test_disjoint_packets_preserve_redaction(tmp_path, monkeypatch, online):
    def size(model, cash):
        assert cash == Decimal(OWNER["cash"]) and model == {"deadline": 1}
        return dict(funding="illustrated", equities=19, sleeve=True)

    def compare(provider, expected, owner, model):
        assert provider == HEADER["provider"] and expected == HEADER["expected"]
        assert owner == OWNER and model == {"deadline": 1}
        return dict(matched=True, missing=6, window="preopen")

    monkeypatch.setattr(funding, "compare", compare)
    monkeypatch.setattr(sizing, "rehearse", size)
    mode, names, data = ("session", ONLINE, HEADER) if online else ("project", OFFLINE, OWNER)
    result = funding_entry.run(tmp_path, mode, message(names, data))
    assert result == (dict(matched=True, missing=6, window="preopen") if online else
                      dict(funding="illustrated", equities=19, sleeve=True))
    assert {p.name for p in tmp_path.rglob("*.py")} == set(names)
    for value in (OWNER["cash"], HEADER["expected"], HEADER["provider"]["key"]):
        assert value not in json.dumps(result)
        assert all(value.encode() not in p.read_bytes() for p in tmp_path.rglob("*.py"))


@pytest.mark.parametrize("mode,names,header,extra", [
    ("opening", ONLINE, HEADER, b""), ("project", ONLINE, OWNER, b""),
    ("session", OFFLINE, HEADER, b""), ("session", ONLINE, HEADER, b"x"),
    ("project", OFFLINE, HEADER, b""), ("session", ONLINE, OWNER, b""),
    ("session", ONLINE + OFFLINE, HEADER, b""), ("session", ONLINE[:-1], HEADER, b""),
    ("project", OFFLINE, dict(cash="00.05"), b""), ("project", OFFLINE, dict(cash=111), b""),
    ("project", OFFLINE, dict(cash="0.00"), b""),
])
def test_malformed_packets_stop_before_read(tmp_path, monkeypatch, mode, names, header, extra):
    monkeypatch.setattr(funding, "compare", lambda *_: pytest.fail("unexpected comparison"))
    monkeypatch.setattr(sizing, "rehearse", lambda *_: pytest.fail("unexpected sizing"))
    with pytest.raises(ValueError):
        funding_entry.run(tmp_path, mode, message(names, header, extra))


@pytest.mark.parametrize("result", [dict(conflict=True), dict(conflict=True, account="bad"),
                                    dict(matched=True, window="opening", missing=False),
                                    dict(matched=True, window="opening", missing=1)])
def test_only_redacted_conflict_crosses_boundary(tmp_path, monkeypatch, result):
    monkeypatch.setattr(funding, "compare", lambda *_: result)
    if result == {"conflict": True}:
        assert funding_entry.run(tmp_path, "session", message(ONLINE, HEADER)) == result
    else:
        with pytest.raises(ValueError):
            funding_entry.run(tmp_path, "session", message(ONLINE, HEADER))


def test_insufficient_basket_cannot_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(sizing, "rehearse", lambda *_: dict(funding="insufficient", equities=0, sleeve=False))
    with pytest.raises(ValueError):
        funding_entry.run(tmp_path, "project", message(OFFLINE, OWNER))
