"""The spin proof remains private and cannot turn a status string into an accepted date."""

from datetime import timedelta
import json
from uuid import UUID

import pytest

from aegis_backup import archive, envelope
from aegis_capture import replay, spin
from aegis_ira import projection
from aegis_roth import advance
from deploy import aegis_cold_journal as cold
from stocker_batch import aegis_journal as log, aegis_reviewed as reviewed, rc1_actions
from stocker_batch.planning import PlanningRefused
from stocker_batch.postgres import canonical_json
from test_roth_reviewed_restore import DEC, MON, TUE, TOOLS, _copy, sample
from test_roth_spin import MATCH
from test_roth_spin_restore import _inputs, _terms


EXPECTED = MATCH.decode("ascii")


class _SyntheticReader(reviewed.Close):
    """Only for the fixture's UUID. Derive the FLEX proof anew on every cold reconstruction."""

    def compare(self, state, observation, previous, terms, *, unheld):
        assert observation.receipt.session == self.day == DEC and unheld is not None
        with pytest.raises(PlanningRefused) as failure:
            replay._comparison(state, observation, previous, terms, unheld, [])
        review = spin.inspect(failure.value, replay._comparison)
        assert review.proof is not None and review.proof.event == UUID(int=554)
        assert review.status("MATCH") == MATCH
        witnessed = []
        actual, reference, audit = review.proof.compare(
            replay._comparison, state, observation, previous, terms, unheld, witnessed)
        assert actual is not reference and actual == reference and audit == witnessed
        return actual, reference, audit

    def outcome(self, audit, reviews, lineage):
        assert [(item["rule"], item["symbol"]) for item in audit] == [
            ("unowned-rate", "ESLT"), ("spin-identity", "FLEX")]
        assert reviews == self.reviews == log.digest(log.encode(audit)) and lineage == self.lineage


def test_held_hashes_match_independent_archive_and_roll_forward(tmp_path, monkeypatch):
    if not (TOOLS / "initdb").exists():
        pytest.skip("PostgreSQL 16 tools unavailable")
    tmp_path.chmod(0o700)
    home, shared, pins, frames = _inputs(tmp_path, monkeypatch)
    original = {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    digest = envelope.frame_digest(frames[DEC])
    args = shared, pins, frames[DEC], home, digest
    audit, entries = replay._audit, []

    def observe(*values):
        result = audit(*values)
        entries.append(result[0])
        return result

    # Take independent test inputs from both ORIGINAL private builds.
    # Never derive a reader from the new response.
    with monkeypatch.context() as patch:
        patch.setattr(replay, "_audit", observe)
        assert replay.spin_review(*args) == MATCH
    assert len(entries) == 2 and entries[0] == entries[1]
    raw = entries[0]
    row = json.loads(raw)
    source = json.loads(log.read(frames[DEC] / "day.json"))
    fields = dict(previous=pins["lineage"], receipt=source["receipt_sha256"], observation=source["digest"],
                  supplement=log.digest(log.read(frames[DEC] / "context.json")),
                  reviews=log.digest(log.encode(row["action_reviews"])), lineage=log.digest(raw))
    evidence = replay.spin_witness(*args, expected=EXPECTED)
    assert reviewed.CLOSES == () and envelope.frame_digest(frames[DEC]) == digest
    assert original == {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    with monkeypatch.context() as patch:
        # Even the correct hashes supplied to a rate-only reader must refuse this spin.
        patch.setattr(reviewed, "CLOSES", (reviewed.Close(day=DEC, **fields),))
        incompatible = _copy(shared, pins, tmp_path / "incompatible")
        with pytest.raises(PlanningRefused) as refusal:
            advance.advance(incompatible, pins, frames[DEC], DEC)
        assert refusal.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
        assert len(list(incompatible.glob("*.verified.json"))) == 1

    previous = pins["shared_sha256"]
    shared = _copy(shared, pins, tmp_path / "isolated")
    with monkeypatch.context() as patch:
        patch.setattr(reviewed, "CLOSES", (_SyntheticReader(day=DEC, **fields),))
        for day, books, following in ((DEC, 63, MON), (MON, 64, TUE), (TUE, 64, TUE + timedelta(days=1))):
            now = sample.closing_calendar(day).session_close(day).to_pydatetime() + timedelta(hours=1)
            patch.setattr(cold.daily.aegis_context, "_clock", lambda: now)
            result = advance.advance(shared, pins, frames[day], day)
            assert result["books"] == books and result["voters"] == 60
            assert result["recovery_hold"] and not result["trading_enabled"]
            pins = {k: result[k] for k in pins}
            shared = _copy(shared, pins, tmp_path / str(day))
            model = projection.project(shared, pins)
            assert not model["blocked"] and model["next"] == str(following)
            retained = tmp_path / f"restore-{day}"
            archive.restore(shared, pins["shared_sha256"], pins["lineage"], retain=retained)
            assert log.read(retained / f"replay/history/{DEC}.json") == raw
            latest = log.read(retained / "replay/latest.gz")
            assert latest[:64] == pins["lineage"].encode()
            state = log.unpack(latest[64:])
            watch = state.get("announcements", {}).get(str(UUID(int=25)), [])
            expected = [rc1_actions.fingerprint("spin_offs", _terms("AXM"))] if day == DEC else []
            assert [item["fingerprint"] for item in watch] == expected
            if day == DEC:
                assert pins["lineage"] == fields["lineage"]
                assert envelope.frame_digest(retained / "manifest") == pins["shared_sha256"]
                assert evidence == canonical_json(dict(
                    fields, prior_shared=previous, frame=digest, shared_sha256=pins["shared_sha256"],
                    result=EXPECTED, admitted=False, held=True, trading=False, books=63, voters=60,
                    close=str(DEC), format="aegis-held-review/1"))
    assert reviewed.CLOSES == ()
    monkeypatch.setattr(cold.daily.aegis_context, "_clock", lambda: now)
    with pytest.raises(PlanningRefused) as refusal:
        projection.project(shared, pins)
    assert refusal.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
