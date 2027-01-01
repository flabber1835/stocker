"""One held rehearsal inside the offline guest. No collector, receipt publication or account."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from inspect import unwrap
import json

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store
from aegis_backup import archive_replay, capture, database, envelope, recovery, roth_guest
from aegis_roth import advance
from deploy import aegis_cold_journal as cold
from stocker_batch import aegis_amendments, aegis_issuer, aegis_journal as log, aegis_panel, rc1_actions
from stocker_batch import aegis_notices, aegis_transforms
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.postgres import canonical_json

from . import rate_rule
from .rate import review
from .rate_rule import rate_screen


_PRIOR = date(2026, 12, 30)
_DAY = date(2026, 12, 31)
_REPORT = "R540|1|0.832|XXX|2027-01-04|CHANGED|NO|NO"


def _operations():
    # Keep the innermost known operation. A generic require() can occur
    # anywhere. Its text, line number and input values are not evidence.
    steps = {
        advance._candidate: "01", store.open_into: "02", database._cluster: "03",
        database._connect: "04", archive_days.import_days: "05", advance._issuer_continuity: "06",
        cold.build: "07", cold._evidence: "08", cold._rebuild: "09", _expected: "10",
        rate_rule._rule_event: "18", aegis_amendments._components: "19",
        aegis_amendments._check_identity: "20", rate_rule._rule_identity: "35",
        rate_rule.rate_screen: "36", _comparison: "37", _paired: "38",
        aegis_panel.roll: "40", aegis_panel._actions: "41", aegis_panel._update: "42",
        aegis_panel._events: "43", aegis_transforms.resolve: "44", aegis_issuer.supplement: "45",
        aegis_notices.track: "46", aegis_notices.missing_due: "47", aegis_panel._restart_unowned: "48",
        log.market_context: "50", log.transition: "51", log.books.advance: "52", log.books.ranked: "53",
        log.books.one: "54", log.books.validate: "55", log._compare: "56", log._ballot: "57",
        log.append: "58", log.restore: "59", archive._publish: "60", archive_replay.proofs: "61",
        archive_days.export_days: "62", store.put: "63", archive._rebuild: "64",
        archive_replay.replay: "65", commit.manifest: "66", store.size: "67",
    }
    return tuple((unwrap(fn).__code__, label) for fn, label in steps.items())


def _substep(failure):
    """Only reviewed guard identifiers and code objects. Never format the exception."""
    if type(failure) is rate_rule.Refused and type(failure.step) is rate_rule.Refusal:
        return failure.step.value
    result = "00"
    trace = failure.__traceback__
    while trace is not None:
        for code, label in _OPERATIONS:
            if trace.tb_frame.f_code is code:
                result = label
                break
        trace = trace.tb_next
    return result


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


def _comparison(state, observation, previous, terms, unheld, witnessed):
    require(not witnessed and state["session"] == str(_PRIOR) and len(state["books"]) == 63)
    expected = _expected(previous, observation.actions)
    actual, baseline, audit = rate_screen(state, observation, previous, terms, unheld=unheld)
    require(actual is not None and baseline is not actual and actual == baseline
            and audit == [expected] and _expected(previous, observation.actions) == expected)
    witnessed.append(expected)
    return actual, baseline, audit


@contextmanager
def _paired():
    """One comparison per cold build. All earlier dates retain the installed behavior."""
    original = aegis_amendments.screen
    witnessed = []

    def screen(state, observation, previous, terms, *, unheld=None):
        if observation.receipt.session != _DAY:
            return original(state, observation, previous, terms, unheld=unheld)
        # journal.transition independently advances the reference controller and compares
        # serialized books, close, decision and votes whenever the reference is present.
        return _comparison(state, observation, previous, terms, unheld, witnessed)

    aegis_amendments.screen = screen
    try:
        yield witnessed
        require(len(witnessed) == 1 and aegis_amendments.screen is screen)
    finally:
        aegis_amendments.screen = original


_OPERATIONS = _operations()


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
    stage = "C546.20"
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
            stage = "C546.21"
            # Reproduce the strict refusal before introducing any code substitution.
            require(review(shared, pins, frame, work, digest) == _REPORT)
            stage = "C546.22"
            held = work / "held"
            roth_guest._proof(held, selected)
            old = capture.read_json(held / "manifest/shared.json")
            row, context = archive_days._read(frame, _DAY)
            require(envelope.frame_digest(frame) == digest)
            stage = "C546.23"
            tools = archive._tools(None)
            frames, days = commit.references(shared, pins["shared_sha256"], pins["lineage"])
            scratch = work / "candidate"
            scratch.mkdir(mode=0o700)
            with store.writer(scratch):
                commit.copy_frames(shared, scratch, frames, days)
                stage = "C546.24"
                with _paired() as first:
                    tip, key = advance._candidate(work, scratch, old, row, context, tools)
                stage = "C546.25"
                candidate = archive._market_result(work, tip, key)
                original = _audit(work, tip, row, context, pins["lineage"], first)
                store.check_day(scratch, _DAY, digest)
                stage = "C546.26"
                with recovery._scratch() as detached:
                    with _paired() as second:
                        replay = archive._rebuild(detached, scratch, key, tip.lineage, tools,
                                                  store.size(scratch, key), scratch)
                    stage = "C546.27"
                    result = archive._market_result(detached, replay, key)
                    require(first == second and canonical_json(result) == canonical_json(candidate)
                            and original == _audit(detached, replay, row, context, pins["lineage"], second))
                    new = capture.read_json(detached / "manifest/shared.json")
                    advance._continuity(old, new, _DAY, digest)
            stage = "C546.28"
            require(envelope.frame_digest(frame) == digest and roth_guest._shared(shared, pins) == selected)
            archive._held(root)
            stage = "C546.29"
        return "R546.OK.63.60"
    except Exception as failure:
        if stage in ("C546.24", "C546.26"):
            try:
                return stage + "." + _substep(failure)
            except Exception:
                return stage + ".00"
        return stage
