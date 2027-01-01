"""Carry the proved notice through fresh, private SQL restores. No approved close."""

from datetime import timedelta
import json
from uuid import UUID

import pytest

from aegis_backup import archive, envelope
from aegis_capture import replay
from aegis_ira import projection
from aegis_roth import advance
from deploy import aegis_cold_journal as cold
from stocker_batch import aegis_journal as log, aegis_reviewed, rc1_actions
from stocker_batch.postgres import canonical_json
import test_roth_reviewed_restore as recovery
from test_roth_reviewed_restore import DEC, MON, PRIOR, TUE, sample
from test_roth_spin import HELD, KEY
from test_aegis_actions import spinoff


def _terms(symbol):
    return spinoff(id=str(UUID(int=554)), source_symbol="FLEX", source_cusip="Y2573F102",
                   new_symbol=symbol, new_cusip="05460J100", record_date="2026-12-21",
                   ex_date=str(MON), process_date=str(MON), payable_date=str(MON))


def _inputs(root, monkeypatch, *, duplicate=False):
    assets, capture = sample._assets, recovery._capture

    def unowned():
        rows = assets()
        listing = rows[str(UUID(int=25))]
        listing.update(ticker="FLEX", cusip="Y2573F102")
        # Keep the listing in the top 25 price series but outside the 20 purchases.
        listing["closes"] = [listing["raw"] + (253 - j) * 0.25 for j in range(254)]
        return rows

    def announced(day, rows):
        # Keep the unrelated helper's cash claim but no special-flag revision.
        current = capture(day, [dict(row, special=False) if row["symbol"] == "T1" else row for row in rows])
        if day >= PRIOR:
            row = _terms("AXMVV" if day == PRIOR else "AXM")
            if duplicate and day == PRIOR:
                row = dict(_terms("FLEX"), new_cusip="Y2573F102")
            elif duplicate and day == DEC:
                row = _terms("AXMVV")
            current.groups["spin_offs"] = [row]
            rc1_actions._validate(current.groups, current.start, current.end, set(), frozen=True)
        return current

    monkeypatch.setattr(sample, "_assets", unowned)
    monkeypatch.setattr(recovery, "_capture", announced)
    shared, pins, _ = recovery._epoch(root, monkeypatch)
    home = root / "private"
    home.mkdir(mode=0o700)
    log.write(home / "HOLD", archive.HOLD)
    frames = recovery._frames(home, monkeypatch)
    now = sample.closing_calendar(DEC).session_close(DEC).to_pydatetime() + timedelta(hours=1)
    monkeypatch.setattr(cold.daily.aegis_context, "_clock", lambda: now)
    previous = advance.advance(shared, pins, frames[PRIOR], PRIOR)
    pins = {k: previous[k] for k in pins}
    return home, recovery._copy(shared, pins, home / "shared"), pins, frames


def test_duplicate_parent_rebuilds_and_restores_native_watch_privately(tmp_path, monkeypatch):
    if not (recovery.TOOLS / "initdb").exists():
        pytest.skip("PostgreSQL 16 tools unavailable")
    tmp_path.chmod(0o700)
    home, shared, pins, frames = _inputs(tmp_path, monkeypatch, duplicate=True)
    original = {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    digest = envelope.frame_digest(frames[DEC])
    args = shared, pins, frames[DEC], home, digest
    assert replay.spin_review(*args) == HELD.encode()
    audit, builds = replay._audit, []

    def observe(root, tip, *rest):
        watch, = tip.state["announcements"][KEY]
        assert watch["fingerprint"] == rc1_actions.fingerprint("spin_offs", _terms("AXMVV"))
        entry = log.read(root / f"replay/history/{DEC}.json")
        builds.append((root, entry, envelope.frame_digest(root / "manifest") if builds else None))
        return audit(root, tip, *rest)

    monkeypatch.setattr(replay, "_audit", observe)
    evidence = replay.duplicate_witness(*args, expected=HELD)
    (first, entry, _), (second, restored, key) = builds
    assert first != second and not first.exists() and not second.exists() and entry == restored
    reviews = json.loads(entry)["action_reviews"]
    assert [(row["rule"], row["symbol"]) for row in reviews] == [
        ("unowned-rate", "ESLT"), ("spin-identity", "FLEX")]
    source = json.loads(log.read(frames[DEC] / "day.json"))
    assert evidence == canonical_json(dict(
        format="aegis-held-review/1", close=str(DEC), result="R564|DUPLICATE|63|60", books=63, voters=60,
        held=True, admitted=False, trading=False, prior_shared=pins["shared_sha256"], previous=pins["lineage"],
        receipt=source["receipt_sha256"], observation=source["digest"], frame=digest,
        supplement=log.digest(log.read(frames[DEC] / "context.json")), reviews=log.digest(log.encode(reviews)),
        lineage=log.digest(entry), shared_sha256=key))
    assert original == {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    assert envelope.frame_digest(frames[DEC]) == digest and aegis_reviewed.CLOSES == ()


def test_spin_detached_watch_ex_date_and_next_restart(tmp_path, monkeypatch):
    if not (recovery.TOOLS / "initdb").exists():
        pytest.skip("PostgreSQL 16 tools unavailable")
    tmp_path.chmod(0o700)
    home, shared, pins, frames = _inputs(tmp_path, monkeypatch)
    args = shared, pins, frames[DEC], home, envelope.frame_digest(frames[DEC])
    assert replay.announcements(*args) == b"R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other"
    original = {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    proofs = []
    paired = replay._paired

    def observe(proof=None):
        if proof is not None:
            proofs.append(proof)
        return paired(proof) if proof is not None else paired()

    with monkeypatch.context() as patch:
        patch.setattr(replay, "_paired", observe)
        code = replay.spin_review(*args)
        assert code == b"R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000"
    assert len(proofs) == 2 and proofs[0] == proofs[1]
    assert original == {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    assert envelope.frame_digest(frames[DEC]) == args[-1] and aegis_reviewed.CLOSES == ()

    # Test harness only. Apply the same proof once in each fresh cold build.
    # Production has no exception, including after a successful comparison.
    build = cold.build
    seen = []

    def detached(root, db, snapshot, seed, actions, contexts, due, **kwargs):
        if due < DEC:
            return build(root, db, snapshot, seed, actions, contexts, due, **kwargs)
        with paired(proofs[0]) as audit:
            tip, controller = build(root, db, snapshot, seed, actions, contexts, due, **kwargs)
        assert len(audit) == 2 and audit[0]["rule"] == "unowned-rate"
        watch = tip.state.get("announcements", {}).get(str(UUID(int=25)), [])
        expected = [rc1_actions.fingerprint("spin_offs", _terms("AXM"))] if due == DEC else []
        assert [item["fingerprint"] for item in watch] == expected
        seen.append((due, tip.lineage))
        return tip, controller

    with monkeypatch.context() as patch:
        patch.setattr(cold, "build", detached)
        for day, count, following in [(DEC, 63, MON), (MON, 64, TUE), (TUE, 64, TUE + timedelta(days=1))]:
            seen.clear()
            now = sample.closing_calendar(day).session_close(day).to_pydatetime() + timedelta(hours=1)
            patch.setattr(cold.daily.aegis_context, "_clock", lambda: now)
            receipt = advance.advance(shared, pins, frames[day], day)
            assert receipt["books"] == count and receipt["voters"] == 60
            assert receipt["recovery_hold"] and not receipt["trading_enabled"]
            pins = {k: receipt[k] for k in pins}
            shared = recovery._copy(shared, pins, tmp_path / str(day))
            projected = projection.project(shared, pins)
            assert not projected["blocked"] and projected["next"] == str(following)
            assert [pair for pair in seen if pair[0] == day] == [(day, pins["lineage"])] * 3
    monkeypatch.setattr(cold.daily.aegis_context, "_clock", lambda: now)
    with pytest.raises(sample.PlanningRefused) as refusal:
        projection.project(shared, pins)
    assert refusal.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    assert aegis_reviewed.CLOSES == ()
