"""Backups must prove an invested chain, including sessions with no orders."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from aegis_backup import journal as audit
from stocker_batch import aegis_journal as log, execution, paper_coordination as coord, v3_broker
from stocker_batch.alpaca_paper import PaperReadBlocked
from test_aegis_continuation import _advance, _following, _opening
from test_aegis_paper import case
from test_rc1_approval import journal


def _record(folder, close):
    reading = close.reading
    raw = log.encode(dict(session=str(reading.session), decision=log.decision(reading),
                          receipt=close.receipt, previous=close.parent))
    log.write(folder / "history" / f"{reading.session}.json", raw)
    return replace(close, lineage=log.digest(raw))


@pytest.fixture
def invested(journal, tmp_path, monkeypatch):
    (tmp_path / "history").mkdir(mode=0o700)
    broker, mandate, close = case(monkeypatch)
    mandate = replace(mandate, recurring=True, last=mandate.first + timedelta(days=14))
    close = _record(tmp_path, close)
    broker.history = {}
    monkeypatch.setattr(v3_broker, "activity_history", lambda client, day: ([], broker.history.get(day, ())))
    assert _opening(journal, broker, mandate, close)["filled"] == 4
    following = _record(tmp_path, _following(broker, close, close.reading.target))
    _advance(broker, monkeypatch)
    assert _opening(journal, broker, mandate, following)["filled"] == 0
    return journal, tmp_path, mandate, following.reading


def test_verified_formation_and_quiet_morning_or_evening(invested):
    db, folder, binding, reading = invested
    expected = dict(opening=str(reading.next_open), approvals=2, orders=4, positions=4)
    assert audit.verify(*invested) == expected
    cal = audit.closing_calendar(reading.session)
    evening = replace(reading, session=reading.next_open, next_open=cal.next_session(reading.next_open).date())
    assert audit.verify(db, folder, binding, evening) == expected
    with pytest.raises(ValueError):
        audit.verify(db, folder, replace(binding, last=binding.last + timedelta(days=1)), reading)


def test_detached_replay_uses_only_account_grants(invested):
    db, replay, binding, reading = invested
    account = replay / "account"
    account.mkdir(mode=0o700)
    records = account / "records"
    records.mkdir(mode=0o700)
    assert audit.verify(db, account, binding, reading, history=replay / "history") == audit.verify(*invested)
    # This journal has no completion receipts. A grant on the private side must block it.
    log.write(records / f"max-consumed-{audit.aegis_evidence._PERMIT}.json", b"unmatched")
    with pytest.raises(ValueError):
        audit.verify(db, account, binding, reading, history=replay / "history")


def test_historical_proof_never_reads_a_current_issuer_cache(invested, monkeypatch):
    from stocker_batch import rc1_admission
    monkeypatch.setattr(rc1_admission, "_reference", lambda: pytest.fail("fresh issuer lookup"))
    assert audit.verify(*invested)["orders"] == 4


@pytest.mark.parametrize("fault", ["unknown", "lost", "missing-quiet", "pending", "claim", "wrong-lineage",
                                   "duplicate-id", "dispute"])
def test_no_substitute_for_original_receipts(invested, fault):
    db, folder, binding, reading = invested
    if fault == "unknown":
        db.execute(f"""UPDATE {execution.INTENTS} SET result='{{"status":"unknown"}}' WHERE security_id='BIL'""")
    if fault == "lost":
        db.execute(f"DELETE FROM {execution.INTENTS} WHERE security_id='BIL'")
    if fault == "missing-quiet":
        db.execute(f"DELETE FROM {execution.PREFLIGHT} WHERE target_session=%s", (reading.next_open,))
    if fault == "pending":
        db.execute(f"UPDATE {coord.APPROVALS} SET rc1_verified_at=NULL")
    if fault == "claim":
        db.execute(f"DELETE FROM {coord.CLAIMS}")
    if fault == "wrong-lineage":
        path = folder / "history" / f"{reading.session}.json"
        log.write(path, log.read(path) + b" ", cache=True)
    if fault == "duplicate-id":
        db.execute(f"""UPDATE {execution.INTENTS} SET result=jsonb_set(result,'{{broker_order_id}}',
                        (SELECT result->'broker_order_id' FROM {execution.INTENTS} WHERE security_id='BIL'))""")
    if fault == "dispute":
        db.execute("""INSERT INTO stocker_rebuild.plan_disputes
                      (target_session,plan_request_id,conflict_request_id,incoming)
                      VALUES (%s,'original','other','{}')""", (binding.first,))
    with pytest.raises((ValueError, PaperReadBlocked)):
        audit.verify(*invested)


def test_gap_cannot_be_a_valid_continuation():
    day = audit.host.DAY
    cal = audit.closing_calendar(day)
    second = cal.next_session(day).date()
    third = cal.next_session(second).date()
    mandate = SimpleNamespace(first=day, last=third, paper="paper")
    reading = SimpleNamespace(session=second, next_open=third)
    rows = [(d, str(d), "paper", True, True) for d in (day, second, third)]
    assert audit._sessions(rows, mandate, reading) == third
    for broken in (rows[::2], rows[1:], rows[:1], rows + [rows[-1]], []):
        with pytest.raises(ValueError):
            audit._sessions(broken, mandate, reading)


@pytest.mark.parametrize("fault", ["missing", "first", "date", "permit", "time", "links", "count"])
def test_consumed_completion_evidence_is_linked_to_the_receipts(tmp_path, monkeypatch, fault):
    day = str(audit.host.DAY)
    receipts = []
    prior = None
    for version, count in ((1, 10), (2, 8)):
        item = dict(version=version, session=day)
        permit = audit.aegis_evidence._digest(item)
        monkeypatch.setattr(audit.aegis_evidence, "_PERMIT" if version == 1 else "_PERMIT2", permit)
        receipts.extend(dict(max_completion=dict(item, start=str(version))) for _ in range(count))
        path = tmp_path / f"max-consumed-{permit}.json"
        grant = dict(permit=permit, day=day, start=str(version))
        if prior:
            grant["first_consumed"] = prior
        else:
            first = path
        log.write(path, log.encode(grant))
        prior = log.digest(log.read(path))
    audit._grants(tmp_path, receipts)
    if fault == "missing":
        path.unlink()
    elif fault == "first":
        log.write(first, log.read(first) + b" ", cache=True)
    elif fault == "count":
        receipts.pop()
    else:
        grant[dict(date="day", permit="permit", time="start", links="first_consumed")[fault]] = "changed"
        log.write(path, log.encode(grant), cache=True)
    with pytest.raises((ValueError, FileNotFoundError)):
        audit._grants(tmp_path, receipts)


@pytest.mark.parametrize("fault", ["cash", "shares", "asset"])
def test_later_approval_requires_the_actual_prior_inventory(invested, monkeypatch, fault):
    db, _, binding, reading = invested
    closing = audit.rc1_resolution.closing

    def changed(connection, selected, key):
        cash, balances = closing(connection, selected, key)
        if selected.plan.target_session == binding.first:
            if fault == "cash":
                cash += 1
            else:
                balances["BIL"] += 1
        return cash, balances

    if fault == "asset":
        approval = coord.find_session_approval(db, binding.paper, reading.next_open)
        selected = audit.rc1_approval.load(db, binding.paper, reading.next_open, approval.approval_id)
        selected.saved["proposal"]["account"]["assets"]["BIL"] = str(audit.UUID(int=999))
        with pytest.raises(PaperReadBlocked):
            audit._basis(db, selected)
    else:
        monkeypatch.setattr(audit.rc1_resolution, "closing", changed)
        with pytest.raises(PaperReadBlocked):
            audit.verify(*invested)
