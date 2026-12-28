"""Cold installer safety on a simulated host. No external connections or units."""

from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from deploy import aegis_cold_host as cold


@pytest.fixture
def policy(monkeypatch):
    data = dict(mode="AEGIS_MAX_PAPER_FIRST_V1", revision=cold.switch.PAPER, app=cold.switch.PAPER_APP,
                collector="a" * 64, paper=str(UUID(int=1)), bill=str(UUID(int=2)), first="2026-12-29",
                last="2026-12-29", cash="124999.68")
    shadow = dict(STOCKER_RC1_SHADOW_ACCOUNT=str(UUID(int=3)), STOCKER_PLANNING_DSN="fixture")
    market = dict.fromkeys(cold.alpaca_paper.PAPER_BINDINGS, "fixture")
    monkeypatch.setattr(cold.testudo_host, "_disabled", lambda state: {"application_sha256": "x"})
    monkeypatch.setattr(cold.host.shadow_host, "inspect", lambda *a, **kw: (shadow, "a" * 64))
    monkeypatch.setattr(cold.host.paper_host, "_settings", lambda *_: ("test", market))
    return data


def settings(policy):
    raw = cold.log.encode(policy)
    return cold._authority(raw, cold.log.digest(raw))


@pytest.mark.parametrize("field", ["cash", "mode", "collector", "last", "first", "app",
                                   "revision", "paper", "bill", "extra", "pin"])
def test_exact_single_opening_policy(policy, field):
    assert settings(policy)[0].cash == Decimal("124999.68")
    with pytest.raises(ValueError):
        if field == "pin":
            cold._authority(cold.log.encode(policy), "b" * 64)
        else:
            policy[field] = {"paper": str(UUID(int=3)), "bill": policy["paper"]}.get(field, "different")
            settings(policy)


@pytest.mark.parametrize("when,allowed", [("28T19:59:59", True), ("28T20:00:00", False),
                                          ("29T13:00:00", False), ("27T15:00:00", False)])
def test_cutover_window(monkeypatch, when, allowed):
    now = datetime.fromisoformat("2026-12-" + when + "+00:00")
    monkeypatch.setattr(cold, "datetime", NS(now=lambda _: now))
    if allowed:
        cold._window()
    else:
        with pytest.raises(ValueError):
            cold._window()


@pytest.mark.parametrize("fault", ["account", "cash", "clock", "activity", "bill", "opening"])
def test_read_only_account_checks(monkeypatch, policy, fault):
    mandate = settings(policy)[0]
    now = datetime(2026, 12, 28, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(cold, "datetime", NS(now=lambda _: now, fromisoformat=datetime.fromisoformat))
    account = NS(cash=mandate.cash, equity=mandate.cash, last_equity=mandate.cash)
    monkeypatch.setattr(cold.testudo_rehearsal, "_account", lambda *_: account)
    monkeypatch.setattr(cold.rc1_fractional_power, "_check_power", lambda _: None)
    monkeypatch.setattr(cold.rc1_budget, "limited", lambda _: nullcontext())
    clock = dict(timestamp=now.isoformat(), next_open="2026-12-29T14:30:00+00:00")
    bill = dict(id=policy["bill"], symbol="BIL", status="active", tradable=True, fractionable=True)
    bill["class"] = "us_equity"
    responses = {"/v2/clock": clock, "/v2/assets/BIL": bill, "/v2/account/activities?date=2026-12-28&page_size=100": []}
    client = NS(account_id=mandate.paper, request=lambda path, **_: responses[path])
    cold._account(client, mandate)
    with pytest.raises(cold.host.PaperReadBlocked):
        client.request("/v2/orders", order={})
    if fault == "account":
        client.account_id = mandate.bill
    elif fault == "cash":
        account.cash = account.equity = account.last_equity = mandate.cash - 1
    elif fault == "clock":
        clock["timestamp"] = "2026-12-28T14:58:29+00:00"
    elif fault == "opening":
        clock["next_open"] = now.isoformat()
    elif fault == "activity":
        responses["/v2/account/activities?date=2026-12-28&page_size=100"].append("order")
    else:
        bill["fractionable"] = False
    with pytest.raises(ValueError):
        cold._account(client, mandate)


@pytest.mark.parametrize("fault", ["bound", "pending", "hold", "lock", "write", "late"])
def test_recheck_locked_empty_journal(monkeypatch, policy, fault):
    config = settings(policy)
    checks = []

    def execute(query, *args):
        assert db.read_only and not db.autocommit
        if query == "SHOW transaction_read_only":
            return NS(fetchone=lambda: ("off" if fault == "write" else "on",))
        assert "pg_try_advisory_lock" in query and args == (cold.paper_orders.ACCOUNT_LOCK,)
        return NS(fetchone=lambda: (fault != "lock",))

    db = NS(execute=execute)
    monkeypatch.setattr(cold, "_runtime", lambda: None)
    monkeypatch.setattr(cold, "_account", lambda *a: checks.append("account"))
    monkeypatch.setattr(cold.psycopg, "connect", lambda *a, **kw: nullcontext(db))
    monkeypatch.setattr(cold.host, "_database", lambda _: None)
    monkeypatch.setattr(cold.rc1_paper_check, "planning_guard", lambda *_: nullcontext())
    monkeypatch.setattr(cold.alpaca_paper, "PaperClient", lambda *_: None)
    monkeypatch.setattr(cold.disputes, "paper_held", lambda *_: fault == "hold")

    def journal(*_):
        bound = fault == "bound" or (fault == "late" and checks)
        return config[0].paper if bound else None, [1] if fault == "pending" else []

    monkeypatch.setattr(cold.rc1_approval, "journal_state", journal)
    with pytest.raises(ValueError):
        with cold._guard(config) as confirm:
            confirm()
    assert checks == (["account"] if fault == "late" else [])


@pytest.mark.parametrize("action", ["initialize", "replace", "qualify"])
def test_no_overwrite_without_correct_mode(tmp_path, action, monkeypatch):
    monkeypatch.setattr(cold, "BASE", tmp_path)
    monkeypatch.setattr(cold, "RECOVERY", tmp_path / "backup")
    monkeypatch.setattr(cold, "_runtime", lambda: None)
    monkeypatch.setattr(cold.host, "_read", lambda *_: pytest.fail("read unauthorized policy"))
    (tmp_path / "paper-state").mkdir()
    with pytest.raises(ValueError):
        cold.application(action, tmp_path, tmp_path, "b" * 64, tmp_path / "policy")
    if action != "qualify":
        cold.RECOVERY.mkdir()
        with pytest.raises(ValueError):
            cold.application(action, tmp_path, tmp_path, "b" * 64, None)


@pytest.mark.parametrize("mode", ["initialize", "replace", "qualify", "mismatch"])
def test_whole_cold_path_from_empty_strategy_state(tmp_path, monkeypatch, policy, mode):
    base = tmp_path / "fixture"
    for folder in (base, base / "research"):
        folder.mkdir(mode=0o700)
    monkeypatch.setattr(cold, "BASE", base)
    monkeypatch.setattr(cold, "SOURCE", base / "evidence")
    monkeypatch.setattr(cold, "RECOVERY", base / "retired")
    monkeypatch.setattr(cold.host.timer, "BASE", base)
    monkeypatch.setattr(cold.host.timer, "WORK", base / "paper-state")
    monkeypatch.setattr(cold.daily, "WORK", base / "research/max-state")
    monkeypatch.setattr(cold.daily, "_reader", lambda: nullcontext(NS()))
    monkeypatch.setattr(cold, "_runtime", lambda: None)
    config = settings(policy)
    monkeypatch.setattr(cold.host, "_settings", lambda *_: config)
    monkeypatch.setattr(cold, "_guard", lambda *_: nullcontext(lambda: None))
    monkeypatch.setattr(cold.seed, "capture", lambda folder, _: folder.mkdir(mode=0o700))
    monkeypatch.setattr(cold.switch, "schedule", lambda *a, **kw: None)
    events = []
    monkeypatch.setattr(cold.switch, "control", lambda cmd, *units: events.append(cmd))
    raw = cold.log.encode(policy)
    external = tmp_path / "approved"
    cold.log.write(external, raw)

    def create(root, data):
        for name in cold.switch.PATHS:
            (root / name).mkdir(mode=0o700)
        cold.log.write(root / "research/max-state/source", data)
        cold.log.write(root / "paper-state/mandate.json", raw)

    def build(stage, releases, epoch, evidence, authority, db):
        assert db.read_only and evidence.is_dir() and raw == authority and not any(events)
        (stage / "research").mkdir(mode=0o700)
        create(stage, b"new")
        events.append("built")
        return NS(lineage=cold.pins._ANCHOR), object()

    def compare(previous, fresh, mandate):
        assert mandate == config[0] and fresh[0].lineage == cold.pins._ANCHOR
        events.append(previous.decode())
        return "wrong" if mode == "mismatch" and previous == b"new" else "same"

    monkeypatch.setattr(cold, "_tree", build)
    monkeypatch.setattr(cold, "_running", lambda *_: cold.log.read(cold.daily.WORK / "source"))
    monkeypatch.setattr(cold, "_check", compare)
    if mode != "initialize":
        create(base, b"old")
    action = "replace" if mode == "mismatch" else mode
    args = action, tmp_path, tmp_path, cold.log.digest(raw), external if mode == "initialize" else None
    if mode == "mismatch":
        with pytest.raises(ValueError):
            cold.application(*args)
    else:
        report = cold.application(*args)
        assert report["orders_submitted"] == 0 and report["verified"] == "same"
    expected = {"initialize": ["built", "new", "start"], "qualify": ["built", "old"]}
    assert events == expected.get(mode, ["built", "old", "stop", "new", "start"])
    current = b"old" if mode in ("mismatch", "qualify") else b"new"
    assert cold.log.read(cold.daily.WORK / "source") == current
    assert cold.SOURCE.exists() == (mode != "qualify")
    if mode == "replace":
        assert cold.log.read(cold.RECOVERY / "research/max-state/source") == b"old"
