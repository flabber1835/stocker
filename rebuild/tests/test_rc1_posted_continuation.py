"""Exercise two consecutive openings with a synthetic broker and disposable journals."""

from contextlib import contextmanager
from decimal import Decimal as D
import json
import stat
from uuid import UUID

import pytest

from stocker_batch import execution, paper_morning, postgres, rc1_approval, rc1_auto_open as auto
from stocker_batch import rc1_continuation_input as prepare, rc1_manual
from stocker_batch import rc1_fractional_continuation, rc1_fractional_history, rc1_paper_check as check
from stocker_batch import rc1_paper_inputs as inputs, rc1_posted, rc1_preview, rc1_supervised, rc1_targets, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_rc1_admission import reference
from test_rc1_approval import CLOSE, OPEN, journal
from test_rc1_auto_open import NOW, TODAY
from test_rc1_funding import approve
from test_rc1_issuer_reference import COMMON, asset
from test_rc1_paper_state import planning, planning_dsn, snapshot_reader
from test_rc1_posted_open import CashBroker
from test_rc1_targets import account


def projection(close, opening, assets):
    tickers = {str(assets[name]): name for name in ("A", "N")}
    lots = [dict(slot=i, security_id=sid, issuer_id="SID:" + sid, shares="1", entry_signal="5",
                 age=int(close == OPEN), exit_reason="stop" if close == OPEN and name == "A" else None)
            for i, (sid, name) in enumerate(tickers.items())]
    book = dict(session=str(close), cash="100", formation_started=True, initialized=True, holdings=lots, entries=[])
    return dict(close_session=str(close), target_session=str(opening), shadow_book=book, shadow_nav="1000",
                action_tickers=tickers, target_core_exposure="0.55", prior_exposure=D("0.55"),
                resize_snapshot=None, measurement_state={"live": False})


def first_opening(journal, monkeypatch, scenario):
    a = account(account=CashBroker.account_id, session=str(OPEN), cash="11",
                balances={"A": "2", "N": "18", "BIL": "20" if scenario == "entry" else "1"})
    owners = rc1_fractional_continuation.ownership(projection(CLOSE, OPEN, a.assets), a.assets)
    purchases = [("N", "30"), ("BIL", "50")] if scenario == "clipped" else [("N", "11")]
    legs = [dict(symbol=s, asset_id=str(a.assets[s]), starting_shares=str(a.balances[s]), notional=amount)
            for s, amount in purchases]
    proposal = dict(account=a.model_dump(mode="json"), session=str(OPEN), exposure="0.55",
                    request_id="a" * 64, plan_digest="b" * 64, legs=legs, funding=rc1_posted.POLICY,
                    ownership=owners, entry_slots={})
    if scenario == "zero":
        proposal["fractional_residuals"] = {"BIL": "0"}
    with monkeypatch.context() as initial:
        broker, digest = approve(initial, journal, a, proposal, CashBroker(OPEN, a.assets, price=5))
        assert rc1_supervised.run(journal, broker, "open", OPEN, digest, "planning")["status"] == "verified"
    assert broker.cash == 1 and len(broker.accepted) == 1
    return broker


def publish(planning, mandate, broker, monkeypatch, scenario):
    key, digest = "c" * 64, "d" * 64
    postgres.save_result(planning, key, dict(status="projected"), target=TODAY, payload={})
    planning.execute("INSERT INTO stocker_rebuild.rc1_publication VALUES (%s,%s,%s,2000,%s,%s)",
                     (OPEN, b"today", mandate.shadow, key, digest))

    @contextmanager
    def publication(*args, account=None):
        saved = rc1_preview._current(planning, OPEN, account)[0] if account else None
        yield planning, (key, digest, mandate.shadow, b"today".hex()), saved

    plan = projection(OPEN, TODAY, broker.assets)
    if scenario == "entry":
        broker.assets["X"] = UUID(int=9)
        sid = str(broker.assets["X"])
        plan["action_tickers"][sid] = "X"
        plan["shadow_book"]["entries"] = [dict(slot=2, security_id=sid, issuer_id="SID:" + sid, intended="100")]
        reference(monkeypatch, broker.assets, NOW)

    def identities(*args, prices=None, instruments=None, **kwargs):
        if prices is not None:
            prices.update(dict.fromkeys(broker.assets, D(5)))
        if scenario == "entry":
            for name, uid in broker.assets.items():
                if name != "BIL":
                    instruments[name] = asset(name, number=uid.int), COMMON, OPEN
        return {sid: sid for sid in plan["action_tickers"]}

    monkeypatch.setattr(check, "publication", publication)
    monkeypatch.setattr(rc1_targets.v3_cycle, "approved", lambda *args: plan)
    monkeypatch.setattr(rc1_targets, "_identities", identities)


def continuation(monkeypatch, journal, planning, scenario="clipped"):
    broker = first_opening(journal, monkeypatch, scenario)
    before = auto.coord.find_session_approval(journal, broker.account_id, OPEN)
    history = broker.snapshot().activity
    broker.session, broker.timestamp = TODAY, NOW.isoformat()
    monkeypatch.setattr(v3_broker, "activity_history", lambda c, d: ([], history) if d == OPEN else ([], ()))
    monkeypatch.setattr(v3_broker, "observe", lambda *args, **kwargs: broker.snapshot())
    monkeypatch.setattr(paper_morning, "utcnow", lambda: NOW)
    monkeypatch.setattr(inputs, "PaperClient", CashBroker)
    mandate = auto.Mandate(broker.account_id, UUID(int=12), broker.assets["BIL"], TODAY, TODAY)
    publish(planning, mandate, broker, monkeypatch, scenario)
    return broker, before, mandate


def private_files(monkeypatch, disposable_database, planning, tmp_path, broker, mandate):
    monkeypatch.setattr(auto.paper_orders, "client_from_environment", lambda: broker)
    monkeypatch.setattr(check, "_client", lambda: broker)
    monkeypatch.setenv("STOCKER_PAPER_DSN", disposable_database)
    monkeypatch.setenv("STOCKER_PAPER_COORDINATOR_DSN", disposable_database)
    monkeypatch.setenv("STOCKER_PLANNING_DSN", planning_dsn(planning))
    tmp_path.chmod(0o700)
    pins, output = tmp_path / "pins.json", tmp_path / "opening.json"
    identity = dict(paper=str(mandate.paper), shadow=str(mandate.shadow), bill=str(mandate.bill))
    pins.write_text(json.dumps(identity))
    pins.chmod(0o600)
    return pins, output


@pytest.mark.parametrize("scenario,remaining", [
    ("clipped", {"N": "19", "BIL": "50"}), ("zero", {"BIL": "0"}), ("entry", None),
])
def test_supervised_input(monkeypatch, journal, disposable_database, planning, tmp_path, capsys, scenario, remaining):
    broker, before, mandate = continuation(monkeypatch, journal, planning, scenario)
    pins, output = private_files(monkeypatch, disposable_database, planning, tmp_path, broker, mandate)
    verified = rc1_fractional_history.verified

    def read_only_history(db, selected, key):
        assert db.execute("SHOW transaction_read_only").fetchone() == ("on",)
        return verified(db, selected, key)

    with monkeypatch.context() as preview:
        preview.setattr(rc1_fractional_history, "verified", read_only_history)
        assert prepare.main([str(OPEN), str(pins), str(output)]) == 0
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    raw = output.read_bytes()
    fields = json.loads(raw)
    assert "account" not in fields and fields["price_session"] == str(OPEN)
    assert fields["quotes"] == dict.fromkeys(broker.assets, "5")
    if remaining is None:
        assert "fractional_history" not in fields
    else:
        assert fields["fractional_history"]["approval_id"] == before.approval_id
        assert fields["fractional_history"]["remaining"] == remaining
    report = check.run(planning_dsn(planning), OPEN, output, observe=True)
    assert report["status"] == "preview", report
    if scenario == "entry":
        assert any(leg["symbol"] == "X" and "notional" in leg for leg in report["legs"])
    assert json.loads(capsys.readouterr().out) == dict(
        status="prepared", opening=str(TODAY), mode="continuation", preview_digest=report["preview_digest"])
    assert prepare.run(OPEN, pins, output)["status"] == "blocked" and output.read_bytes() == raw
    assert not auto.coord.find_session_approval(journal, broker.account_id, TODAY)
    assert len(broker.accepted) == 1
    monkeypatch.setattr(rc1_manual, "_confirm", lambda *args: report["preview_digest"])
    assert rc1_manual.run("approve", OPEN, output)["status"] == "approved"
    assert prepare.run(OPEN, pins, tmp_path / "repeat.json")["status"] == "blocked"
    assert len(broker.accepted) == 1


def test_supervised_input_rechecks_history(monkeypatch, journal, disposable_database, planning, tmp_path):
    broker, _, mandate = continuation(monkeypatch, journal, planning)
    pins, output = private_files(monkeypatch, disposable_database, planning, tmp_path, broker, mandate)
    journal.execute("SELECT pg_advisory_lock(%s, %s)", auto.paper_orders.ACCOUNT_LOCK)
    try:
        assert prepare.run(OPEN, pins, output)["status"] == "blocked"
    finally:
        journal.execute("SELECT pg_advisory_unlock(%s, %s)", auto.paper_orders.ACCOUNT_LOCK)
    identity = json.loads(pins.read_text())
    for key in identity:
        pins.write_text(json.dumps(dict(identity, **{key: str(UUID(int=42))})))
        assert prepare.run(OPEN, pins, output)["status"] == "blocked"
    pins.write_text(json.dumps(identity))
    assert prepare.run(CLOSE, pins, output)["status"] == "blocked"
    assert not output.exists()
    result = prepare.run(OPEN, pins, output)
    assert result["status"] == "prepared"
    monkeypatch.setattr(rc1_manual, "_confirm", lambda *args: result["preview_digest"])
    journal.execute(f"UPDATE {execution.PREFLIGHT} SET result=result - 'purchases' WHERE target_session=%s",
                    (OPEN,))
    assert prepare.run(OPEN, pins, tmp_path / "next.json")["status"] == "blocked"
    assert rc1_manual.run("approve", OPEN, output)["status"] == "blocked"
    assert not auto.coord.find_session_approval(journal, broker.account_id, TODAY)
    assert len(broker.accepted) == 1


@pytest.mark.parametrize("fault", [None, "removed", "changed", "journal"])
def test_verified_carry_only(monkeypatch, journal, planning, fault):
    broker, before, mandate = continuation(monkeypatch, journal, planning)
    if fault == "journal":
        journal.execute(f"UPDATE {execution.PREFLIGHT} SET result=result - 'purchases' WHERE target_session=%s",
                        (OPEN,))

    def build(dsn, close, client, *, shadow_account, fractional_history):
        assert fault != "journal"
        assert fractional_history["approval_id"] == before.approval_id
        assert fractional_history["remaining"] == {"N": "19", "BIL": "50"}
        if fault == "removed":
            fractional_history = None
        if fault == "changed":
            fractional_history["remaining"]["N"] = "20"
        return inputs.build(dsn, close, client, shadow_account=shadow_account, fractional_history=fractional_history)

    def run():
        return auto.opening(journal, broker, planning_dsn(planning), mandate, lambda _: mandate, build)

    if fault:
        with pytest.raises(PaperReadBlocked, match="RC1_FUNDING_DISCREPANCY"):
            run()
        assert not auto.coord.find_session_approval(journal, broker.account_id, TODAY)
        assert len(broker.accepted) == 1
        return
    assert run() == dict(status="verified", opening=str(TODAY), filled=2)
    assert run() == dict(status="existing")
    key = auto.coord.find_session_approval(journal, broker.account_id, TODAY).approval_id
    selected = rc1_approval.load(journal, broker.account_id, TODAY, key)
    assert selected.plan.buys == {"N": D(19), "BIL": D(50)}
    assert rc1_fractional_history.verified(journal, selected, key)["remaining"] == {"N": "8", "BIL": "50"}
    assert [(o["symbol"], o.get("notional")) for o in broker.accepted.values()] == [
        ("N", "10"), ("A", None), ("N", "10")]
    assert snapshot_reader(journal, planning, broker.account_id)().tables[execution.INTENTS].rows == 3
