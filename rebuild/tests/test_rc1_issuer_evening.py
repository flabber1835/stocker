from datetime import timedelta
import shutil
import subprocess

import pytest

from deploy import shadow_host as host
from stocker_batch import rc1_issuer_cache as cache
from test_rc1_issuer_cache import NOW, invoke, issuer_env, source
from test_rc1_issuer_reference import EMAIL, URL


def test_only_the_separate_stage_supplies_extra_service(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    regular, extra = tmp_path / "regular", tmp_path / "extra"
    host.stage(host.RELEASE, tmp_path, "revision", regular)
    assert not list(regular.glob("*issuer*"))
    host.stage(host.RELEASE, tmp_path, "revision", extra, issuer_only=True)
    assert {p.name for p in extra.iterdir()} == {"stocker-rc1-issuer.timer", "stocker-rc1-issuer.service"}
    timer = (extra / "stocker-rc1-issuer.timer").read_text()
    assert "Persistent=false" in timer and "18,20,22:25:00 America/New_York" in timer
    unit = (extra / "stocker-rc1-issuer.service").read_text()
    assert "issuer-extra" in unit and "TimeoutStartSec=30s" in unit and "Requires=" not in unit
    if shutil.which("systemd-analyze"):
        subprocess.run(["systemd-analyze", "verify", "--man=no", *extra.iterdir()], check=True)


def test_only_partial_jobs_retry_within_window_without_contact_leaks(tmp_path, source, monkeypatch, capsys):
    monkeypatch.setattr(host, "inspect", lambda *args: ({}, "pin"))
    assert invoke(tmp_path, "issuer-extra") == 0 and not source.reads
    issuer_env(tmp_path)
    body = source.responses[URL]
    source.responses[URL] = OSError(EMAIL)
    assert invoke(tmp_path, "issuer-init") == 1
    assert len(source.reads) == 2
    warning = tmp_path / "issuer-warning"
    assert warning.exists()
    source.now = NOW.replace(hour=22, minute=24)
    assert invoke(tmp_path, "issuer-extra") == 0 and len(source.reads) == 2
    source.now += timedelta(minutes=1)
    assert invoke(tmp_path, "issuer-extra") == 0 and len(source.reads) == 4
    source.responses[URL] = body
    source.now += timedelta(minutes=1)
    assert invoke(tmp_path, "issuer-extra") == 0 and len(source.reads) == 4 and warning.exists()
    source.now += timedelta(hours=2)
    assert invoke(tmp_path, "issuer-extra") == 0 and len(source.reads) == 6 and not warning.exists()
    source.now += timedelta(days=1)
    assert invoke(tmp_path, "issuer-extra") == 0 and len(source.reads) == 6
    output = capsys.readouterr()
    assert EMAIL not in output.out + output.err and "rc1-issuer-queue" in output.out


def test_expired_or_missing_evidence_never_bootstraps(tmp_path, source):
    source.now = NOW.replace(hour=22, minute=25)
    with pytest.raises(ValueError):
        cache.maintain(tmp_path, EMAIL, initialize=True, evening=True)
    with pytest.raises(FileNotFoundError):
        cache.maintain(tmp_path, EMAIL, evening=True)
    assert not source.reads
    source.responses[URL] = TimeoutError()
    assert cache.maintain(tmp_path, EMAIL, initialize=True) == "partial"
    source.now += timedelta(days=4)
    assert cache.maintain(tmp_path, EMAIL, evening=True) == "idle"
    assert len(source.reads) == 2
