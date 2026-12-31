"""5.15 guest packet, explicit release roles and identity checks."""
import json
from pathlib import Path
import sys
from uuid import UUID

import pytest

from aegis_ira import entry, evidence, qualification, session
from aegis_ops import ops_entry
from test_ira_entry import modules, packet

OFFLINE = ("sizing", "guard", "guard_journal", "guard_recovery", "broker", "execution",
           "execution_recovery", "transition", "vault", "qualification")
READER = ("observer", "session", "evidence")
HEADER = {"expected": "dummyNumber", "provider": {"key": "dummyKey", "secret": "dummySecret"}}


@pytest.fixture(autouse=True)
def launch(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])
    monkeypatch.setitem(sys.modules, "__main__", entry)


def message(files=READER, header=HEADER, end=b"", model=None):
    body = json.dumps(model or {"deadline": 8123}).encode()
    return packet(header, modules(*(n + ".py" for n in files)), len(body).to_bytes(4) + body + end)


@pytest.mark.parametrize("change", ["unverified", "identity", "different", "stale"])
def test_identity_correspondence(tmp_path, monkeypatch, change):
    def inspect(provider, expected, model, *, on_identity):
        assert provider == HEADER["provider"] and expected == HEADER["expected"]
        if change in ("different", "stale"):
            on_identity(UUID(int=1))
        return dict(issue=change), None

    def diagnose(provider, expected, model, *, account):
        assert account == UUID(int=1) and model == {"deadline": 8123}
        return (dict(issue="identity"), "identity") if change == "different" else (dict(cents=0), "none")

    monkeypatch.setattr(evidence, "inspect", inspect)
    monkeypatch.setattr(session, "diagnose", diagnose)
    row = ops_entry.run(tmp_path, "session", message())
    if change in ("identity", "different"):
        assert row == {"conflict": True}
    elif change == "stale":
        assert row["value"] == {"cents": 0}
    else:
        assert row["value"] == {"issue": "account"}
    assert "dummy" not in json.dumps(row)
    assert all(b"dummySecret" not in p.read_bytes() for p in tmp_path.rglob("*.py"))


def test_full_mark_packet_is_private_and_separate_from_session_history(tmp_path, monkeypatch):
    assets = [dict(id=str(UUID(int=i + 1)), symbol=f"ABC{i:012d}" if i < 20 else "BIL") for i in range(21)]
    prices = [dict(asset_id=a["id"], symbol=a["symbol"], raw_close="99999999999.123456789", session="2026-12-30")
              for a in assets]
    incoming = dict(deadline=8123, assets=assets, marks=prices, close="2026-12-30", next="2026-12-31",
                    basis="prior-close-v1", receipt="a" * 64, shared_sha256="b" * 64, lineage="c" * 64)

    def inspect(provider, expected, model, *, on_identity):
        assert model == incoming
        on_identity(UUID(int=90))
        return dict(issue="window", marks=21), prices

    def diagnose(provider, expected, model, *, account):
        assert model == {"deadline": 8123} and account == UUID(int=90)
        return dict(issue="stale"), "stale"

    monkeypatch.setattr(evidence, "inspect", inspect)
    monkeypatch.setattr(session, "diagnose", diagnose)
    result = ops_entry.run(tmp_path, "session", message(model=incoming))
    assert result == dict(evidence=dict(issue="window", marks=21), value=dict(issue="stale"), detail="stale")


def test_offline_has_no_credentials_and_private_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(qualification, "drill", lambda model, root, pg: (model, root, pg))
    assert ops_entry.run(tmp_path, "project", message(OFFLINE, {})) == (
        {"deadline": 8123}, tmp_path, Path(entry.KIT) / "runtime/pg16/bin")
    assert not list(tmp_path.rglob("observer.py"))


@pytest.mark.parametrize("mode,files,header,tail", [
    ("project", OFFLINE, HEADER, b""), ("project", READER, {}, b""),
    ("session", OFFLINE, HEADER, b""), ("session", READER[:-1], HEADER, b""),
    ("opening", READER, HEADER, b""), ("session", READER, HEADER, b"trailing"),
    ("session", READER, dict(HEADER, orders=[]), b""),
])
def test_no_mixed_roles(tmp_path, mode, files, header, tail):
    with pytest.raises(ValueError):
        ops_entry.run(tmp_path, mode, message(files, header, tail))
