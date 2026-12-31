"""5.11 guest packet, explicit release roles and identity checks."""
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


def message(files=READER, header=HEADER, end=b""):
    body = json.dumps({"deadline": 8123}).encode()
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
