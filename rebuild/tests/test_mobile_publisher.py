"""Private Linux exports, synthetic sources and a disposable local socket."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
from uuid import UUID

import pytest

from deploy import mobile
from test_rc1_receipt_history import installation
from test_rc1_restart import recover

PAPER, SHADOW = UUID(int=432), UUID(int=891)
NOW = datetime(2026, 12, 11, 18, tzinfo=timezone.utc)


def config(root, **extra):
    path = root / "config.json"
    data = dict(version=1, paper=str(PAPER), shadow=str(SHADOW), socket=str(root / "socket"))
    path.write_text(json.dumps(data | extra))
    path.chmod(0o600)
    return ["--config", str(path)]


def test_isolated_cli_with_no_bindings_emits_one_line_and_no_private_values(tmp_path):
    args = config(tmp_path)
    run = subprocess.run([sys.executable, "-IB", str(Path(mobile.__file__).resolve()), *args, "--stdout"],
                         cwd=tmp_path, capture_output=True, env={"PATH": "/usr/bin:/bin"}, timeout=20, check=True)
    assert len(run.stdout.splitlines()) == 1
    view = json.loads(run.stdout)
    assert view.keys() == {"version", "observed", "account", "plan", "fills", "health"}
    assert view["version"] == 1 and datetime.fromisoformat(view["observed"]).utcoffset() == timedelta(0)
    assert view["account"] is view["plan"] is view["fills"] is None
    assert len(view["health"]) == 3 and all(not check["ok"] for check in view["health"])
    for private in (PAPER, SHADOW, tmp_path):
        assert str(private).encode() not in run.stdout + run.stderr


def test_optional_binding_and_partial_refresh_do_not_disclose_errors(tmp_path, monkeypatch):
    path = tmp_path / "mobile.env"
    path.write_text("\n".join(f"{k}={v}" for k, v in zip(mobile.PAPER_BINDINGS, ("key", "secret", PAPER))))
    path.chmod(0o600)
    client = Mock()
    monkeypatch.setattr(mobile, "PaperClient", client)
    monkeypatch.setattr(mobile.sources, "account", Mock(return_value={"cash": "1"}))
    monkeypatch.setattr(mobile, "_database", Mock(side_effect=[mobile.sources.Stale(), ValueError("secret")]))
    snapshot = mobile._snapshot(PAPER, SHADOW, tmp_path, path, clock=lambda: NOW)
    assert [c["name"] for c in snapshot["health"]] == ["Alpaca", "Wealth Core", "Alpaca fills"]
    assert [c["detail"] for c in snapshot["health"]] == ["Current", "Stale", "Unavailable"]
    assert snapshot["account"] == {"cash": "1"} and snapshot["plan"] is snapshot["fills"] is None
    assert "secret" not in json.dumps(snapshot)
    client.assert_called_once_with("key", "secret", PAPER)
    with pytest.raises(ValueError):
        mobile._account(path, SHADOW)
    path.chmod(0o644)
    with pytest.raises(ValueError):
        mobile._account(path, PAPER)
    client.assert_called_once()


@pytest.mark.parametrize("elapsed", [-1, 90])
def test_snapshot_cannot_refresh_its_own_timestamp(tmp_path, elapsed):
    clock = Mock(side_effect=[NOW, NOW + timedelta(seconds=elapsed)])
    with pytest.raises(ValueError):
        mobile._snapshot(PAPER, SHADOW, tmp_path / "absent", None, clock=clock)


def test_private_atomic_replacement_and_config_refusal(tmp_path, monkeypatch, capsys):
    output = tmp_path / "export"
    output.mkdir(mode=0o700)
    dest = output / "view.json"
    args = config(tmp_path) + ["--output", str(dest)]
    assert mobile.main(args) == 0
    assert dest.stat().st_mode & 0o777 == 0o600
    original = dest.read_bytes()
    assert json.loads(original)["version"] == 1
    with monkeypatch.context() as failure:
        failure.setattr(os, "replace", Mock(side_effect=OSError("secret")))
        assert mobile.main(args) == 1
        assert dest.read_bytes() == original and list(output.iterdir()) == [dest]
    assert mobile.main(args) == 0
    assert mobile.main(config(tmp_path, shadow=str(PAPER)) + ["--stdout"]) == 1
    assert mobile.main(config(tmp_path, market=str(tmp_path / "market.env")) + ["--stdout"]) == 1
    assert mobile.main(config(tmp_path, password="secret") + ["--stdout"]) == 1
    result = capsys.readouterr()
    assert not result.out and "secret" not in result.err


def test_disposable_role_connections_are_read_only_and_separate(installation, monkeypatch):
    _, state, r = installation
    assert recover(r, True)["replayed"] == 4
    socket = state / "socket"
    plan = mobile._database(socket, "planning", r.account, r.now())
    assert plan["close"] == str(r.day)

    def journal(db, owner, now):
        assert owner == PAPER and now == r.now()
        assert db.execute("""SELECT current_user, current_setting('transaction_read_only'),
                             current_setting('transaction_isolation')""").fetchone() == (
            "rc1_paper", "on", "repeatable read")
        return []

    monkeypatch.setattr(mobile.sources, "fills", journal)
    assert mobile._database(socket, "paper", PAPER, r.now()) == []
