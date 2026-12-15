import json
import subprocess
from pathlib import Path

from deploy import inventory


def test_inventory_reports_observations_only(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("STOCKER_PAPER_DSN", "must-stay-private")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, b"must-stay-private"))
    missing = tmp_path / "missing"
    report = inventory.inventory(missing)
    assert "must-stay-private" not in json.dumps(report)
    assert str(tmp_path) not in json.dumps(report)
    assert report["free_bytes"] is None and not missing.exists()
    assert report["status"] == "inventory" and not report["archive_receipts_present"]


def test_optional_receipts_and_unavailable_service(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    archive = tmp_path / "Stocker-Archive-815"
    archive.mkdir()
    (archive / "manifest.json.gz").touch()

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    assert not inventory.inventory(tmp_path)["archive_receipts_present"]
    (archive / "SHA256SUMS.txt").touch()
    result = inventory.inventory(tmp_path)
    assert result["free_bytes"] > 0
    assert result["archive_receipts_present"] is True
    assert result.get("user_manager") is None
