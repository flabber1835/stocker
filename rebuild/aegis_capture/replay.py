"""One held rehearsal inside the offline guest. No collector, receipt publication or account."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import json

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store
from aegis_backup import capture, envelope, recovery, roth_guest
from aegis_roth import advance
from stocker_batch import aegis_amendments, aegis_journal as log, rc1_actions
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.postgres import canonical_json

from .rate import review
from .rate_rule import rate_screen


_PRIOR = date(2026, 12, 30)
_DAY = date(2026, 12, 31)
_REPORT = "R540|1|0.832|XXX|2027-01-04|CHANGED|NO|NO"


def _expected(previous, current):
    """Bind this rehearsal to the original typed rows, independent of the fallback's audit."""
    family = "cash_dividends"
    values = []
    for source, rate in ((previous, Decimal(1)), (current, Decimal("0.832"))):
        row, = [r for r in source.groups[family]
                if r.get("symbol") == "ESLT" and r.get("ex_date") == "2026-12-21"]
        require(type(row["rate"]) is Decimal and row["rate"] == rate and row.get("currency") is None
                and row["payable_date"] == "2027-01-04")
        values.append((row["id"], rc1_actions.fingerprint(family, row)))
    (old, prior), (new, changed) = values
    require(old and old == new and prior != changed)
    return dict(rule="unowned-rate", symbol="ESLT", ex_date="2026-12-21", prior=prior, current=changed)


@contextmanager
def _paired():
    """One comparison per cold build. All earlier dates retain the installed behavior."""
    original = aegis_amendments.screen
    witnessed = []

    def screen(state, observation, previous, terms, *, unheld=None):
        if observation.receipt.session != _DAY:
            return original(state, observation, previous, terms, unheld=unheld)
        require(not witnessed and state["session"] == str(_PRIOR) and len(state["books"]) == 63)
        expected = _expected(previous, observation.actions)
        actual, baseline, audit = rate_screen(state, observation, previous, terms, unheld=unheld)
        require(actual is not None and baseline is not actual and actual == baseline
                and audit == [expected] and _expected(previous, observation.actions) == expected)
        witnessed.append(expected)
        # journal.transition independently advances the reference controller and compares
        # serialized books, close, decision and votes whenever the reference is present.
        return actual, baseline, audit

    aegis_amendments.screen = screen
    try:
        yield witnessed
        require(len(witnessed) == 1 and aegis_amendments.screen is screen)
    finally:
        aegis_amendments.screen = original


def _audit(root, tip, row, context, prior, witnessed):
    entry = log.read(root / "replay/history" / f"{_DAY}.json")
    event = json.loads(entry, object_pairs_hook=unique_keys)
    state = log.serialize(tip.state)
    require(tip.reading.session == _DAY and tip.reading.next_open == date(2027, 1, 4)
            and tip.state["session"] == tip.state["context"]["session"] == str(_DAY)
            and tip.lineage == log.digest(entry) and event["previous"] == prior
            and (event["session"], event["receipt"], event["observation"]) == (str(_DAY), *row[1:3])
            and event["supplement"] == log.digest(context) and event["checkpoint"] == log.digest(state)
            and len(tip.state["books"]) == 63 and event["positions"] == log._positions(tip.state)
            and len(event["ballot"]) == tip.reading.voters == 60
            and event["decision"] == log.decision(tip.reading) and event["action_reviews"] == witnessed
            and "cash_reviews" not in event)
    return entry, state


def rehearse(shared, pins, frame, root, digest):
    """The host also authenticates Q533.CONFLICT.OK, the original price-pair evidence."""
    stage = "C544.20"
    try:
        envelope._private(root)
        archive._held(root)
        require(shared == root / "shared" and frame == root / "day")
        archive._separate(shared, frame)
        require(advance._selection(shared, pins, _DAY) == _PRIOR)
        selected = roth_guest._shared(shared, pins)
        require(selected["books"] == 63 and selected["voters"] == 60)
        archive._reserve(sum(p.lstat().st_size for folder in (frame, shared) for p in folder.iterdir()), root)
        with recovery._scratch() as work:
            stage = "C544.21"
            # Reproduce the strict refusal before introducing any code substitution.
            require(review(shared, pins, frame, work, digest) == _REPORT)
            stage = "C544.22"
            held = work / "held"
            roth_guest._proof(held, selected)
            old = capture.read_json(held / "manifest/shared.json")
            row, context = archive_days._read(frame, _DAY)
            require(envelope.frame_digest(frame) == digest)
            stage = "C544.23"
            tools = archive._tools(None)
            frames, days = commit.references(shared, pins["shared_sha256"], pins["lineage"])
            scratch = work / "candidate"
            scratch.mkdir(mode=0o700)
            with store.writer(scratch):
                commit.copy_frames(shared, scratch, frames, days)
                stage = "C544.24"
                with _paired() as first:
                    tip, key = advance._candidate(work, scratch, old, row, context, tools)
                stage = "C544.25"
                candidate = archive._market_result(work, tip, key)
                original = _audit(work, tip, row, context, pins["lineage"], first)
                store.check_day(scratch, _DAY, digest)
                stage = "C544.26"
                with recovery._scratch() as detached:
                    with _paired() as second:
                        replay = archive._rebuild(detached, scratch, key, tip.lineage, tools,
                                                  store.size(scratch, key), scratch)
                    stage = "C544.27"
                    result = archive._market_result(detached, replay, key)
                    require(first == second and canonical_json(result) == canonical_json(candidate)
                            and original == _audit(detached, replay, row, context, pins["lineage"], second))
                    new = capture.read_json(detached / "manifest/shared.json")
                    advance._continuity(old, new, _DAY, digest)
            stage = "C544.28"
            require(envelope.frame_digest(frame) == digest and roth_guest._shared(shared, pins) == selected)
            archive._held(root)
            stage = "C544.29"
        return "R544.OK.63.60"
    except Exception:
        return stage
