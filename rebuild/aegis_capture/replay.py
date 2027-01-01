"""One held rehearsal inside the offline guest. No collector, receipt publication or account."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from inspect import unwrap
import json
from os.path import lexists
import re

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store
from aegis_backup import archive_replay, capture, database, envelope, recovery, roth_guest
from aegis_roth import advance
from deploy import aegis_cold_journal as cold
from stocker_batch import aegis_amendments, aegis_issuer, aegis_journal as log, aegis_panel, rc1_actions
from stocker_batch import aegis_notices, aegis_transforms, testudo_collection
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
        testudo_collection.check_earlier: "68", testudo_collection.check_announced: "69",
        rc1_actions.check_families: "90", rc1_actions.check_interval: "91",
        aegis_amendments._propose: "92", _additional: "93",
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


def _phase(failure):
    """Identify the independent leg and the projection, without exposing frame locals."""
    phase = "00"
    trace = failure.__traceback__
    while trace is not None:
        code = trace.tb_frame.f_code
        if code in _PHASES:
            phase = _NESTED.get((phase, _PHASES[code]), _PHASES[code])
        trace = trace.tb_next
    return phase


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


def _additional(previous, current, amendment):
    """Bind the second journal entry independently to the captured rows."""
    family = "cash_dividends"
    rows = current.groups[family]
    new, = [r for r in rows if rc1_actions.fingerprint(family, r) == amendment["current"]]
    name = new["symbol"]
    require(name != "ESLT" and name == amendment["symbol"])
    earlier = [r for r in previous.groups[family] if r["id"] == new["id"]]
    if amendment["rule"] == "foreign-special":
        old, = earlier
        require(old["special"] is not new["special"] and old["foreign"] is True
                and rc1_actions.fingerprint(family, dict(old, special=new["special"])) == amendment["current"])
        return dict(rule="foreign-special", symbol=name,
                    prior=rc1_actions.fingerprint(family, old), current=amendment["current"])
    require(amendment["rule"] == "unowned-window" and not earlier and new["foreign"] is True
            and str(previous.end) < new["process_date"] <= str(current.end))
    return dict(rule="unowned-window", symbol=name, ex_date=new["ex_date"], current=amendment["current"])


def _cash_rows(previous, current):
    family = "cash_dividends"
    return tuple(tuple(rc1_actions.fingerprint(family, row) for row in source.groups[family])
                 for source in (previous, current))


def _comparison(state, observation, previous, terms, unheld, witnessed):
    require(not witnessed and state["session"] == str(_PRIOR) and len(state["books"]) == 63)
    expected = _expected(previous, observation.actions)
    rows = _cash_rows(previous, observation.actions)
    actual, baseline, audit = rate_screen(state, observation, previous, terms, unheld=unheld)
    require(actual is not None and baseline is not actual and actual == baseline
            and type(audit) is list and len(audit) in (1, 2) and audit[0] == expected
            and _cash_rows(previous, observation.actions) == rows)
    verified = [expected]
    if len(audit) == 2:
        verified.append(_additional(previous, observation.actions, audit[1]))
    require(verified == audit)
    witnessed.extend(verified)
    return actual, baseline, audit


@contextmanager
def _paired(proof=None):
    """One comparison per cold build. All earlier dates retain the installed behavior."""
    require(cold.ledger is log and log.aegis_amendments is aegis_amendments)
    original = aegis_amendments.screen
    ordinary = getattr(log, "_ordinary_audit", None)  # Absent in the original frozen guest.
    witnessed = []

    def check(day, audit):
        if day == _DAY:
            require(bool(witnessed) and log.encode(audit) == log.encode(witnessed))
        else:
            ordinary(day, audit)

    def screen(state, observation, previous, terms, *, unheld=None):
        if observation.receipt.session != _DAY:
            return original(state, observation, previous, terms, unheld=unheld)
        # journal.transition independently advances the reference controller and compares
        # serialized books, close, decision and votes whenever the reference is present.
        if proof is not None:
            return proof.compare(_comparison, state, observation, previous, terms, unheld, witnessed)
        return _comparison(state, observation, previous, terms, unheld, witnessed)

    watch = type(proof) is _WatchReplay
    if watch:
        require(log._compare is proof.original_compare)
        log._compare = proof.economics
    aegis_amendments.screen = screen
    try:
        if ordinary is not None:
            log._ordinary_audit = check
        yield witnessed
        require(len(witnessed) in (1, 2) and aegis_amendments.screen is screen)
    finally:
        if ordinary is not None:
            log._ordinary_audit = ordinary
        aegis_amendments.screen = original
        if watch:
            log._compare = proof.original_compare


_OPERATIONS = _operations()
_PHASES = {
    _comparison.__code__: "01", rate_rule.rate_screen.__code__: "02",
    rate_rule._rate_proof.__code__: "03", rate_rule._disjoint.__code__: "04",
    rate_rule._ordinary_only.__code__: "05", rate_rule._rate_only.__code__: "06",
    rate_rule._actual.__code__: "07", rate_rule._baseline.__code__: "08",
    _additional.__code__: "09",
}
_NESTED = {("06", "03"): "10", ("06", "07"): "11", ("06", "08"): "12"}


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


_SUCCESS = ("R548.ONE.63.60", "R548.TWO.63.60")


def _unapproved():
    # The original offline guest predates both policy and the ordinary audit check.
    if hasattr(log, "aegis_reviewed"):
        closes = log.aegis_reviewed.CLOSES
        require(callable(getattr(log, "_ordinary_audit", None)) and type(closes) is tuple and not closes)
    else:
        require(not hasattr(log, "_ordinary_audit"))


def _evidence(status, selected, digest, entry, key, witnessed):
    event = json.loads(entry, object_pairs_hook=unique_keys)
    ordered = log.encode(event["action_reviews"])
    require(ordered == log.encode(witnessed))
    hashes = dict(prior_shared=selected["shared_sha256"], previous=selected["lineage"], frame=digest,
                  receipt=event["receipt"], observation=event["observation"], supplement=event["supplement"],
                  reviews=log.digest(ordered), lineage=log.digest(entry), shared_sha256=key)
    require(all(store.pin(value) != "0" * 64 for value in hashes.values())
            and hashes["previous"] != hashes["lineage"] and hashes["prior_shared"] != key)
    payload = canonical_json(dict(format="aegis-held-review/1", close=str(_DAY), result=status, books=63,
                                  voters=60, held=True, admitted=False, trading=False, **hashes))
    require(len(payload) <= 1024)
    return payload


def _run(shared, pins, frame, root, digest, *, evidence=False, expected=None, diagnostic=False,
         describe=False, proof=None, duplicate=False, inventory=False):
    stage = "C548.20"
    try:
        if inventory:
            require(diagnostic and describe and not duplicate)
        if describe:
            require(diagnostic and proof is None)
        if duplicate:
            from . import spin
            require((diagnostic and describe) or
                    (evidence and type(proof) is spin.Duplicate and expected == spin.HELD))
        if proof is not None:
            require(not diagnostic)
            if type(proof) is _WatchReplay:
                from . import spin
                require(evidence and not duplicate and type(expected) is str and expected == spin.HELD)
            elif evidence and not duplicate:
                from . import spin
                require(type(expected) is spin.Review and type(proof) is spin.Proof and proof is expected.proof)
            elif not evidence:
                require(expected is None)
            _unapproved()
        if diagnostic:
            require(not evidence and expected is None)
            _unapproved()
            guards = aegis_amendments.screen, getattr(log, "_ordinary_audit", None)
        if evidence and proof is None:
            require(type(expected) is str and expected in _SUCCESS)
            _unapproved()
        envelope._private(root)
        archive._held(root)
        require(shared == root / "shared" and frame == root / "day")
        archive._separate(shared, frame)
        require(advance._selection(shared, pins, _DAY) == _PRIOR)
        selected = roth_guest._shared(shared, pins)
        require(selected["books"] == 63 and selected["voters"] == 60)
        archive._reserve(sum(p.lstat().st_size for folder in (frame, shared) for p in folder.iterdir()), root)
        with recovery._scratch() as work:
            stage = "C548.21"
            if type(proof) is _WatchReplay:
                # The generic screen itself requires the refusal on both real paths.
                _watch_seed(shared, pins, frame, work, digest)
            else:
                require(review(shared, pins, frame, work, digest) == _REPORT)
            stage = "C548.22"
            held = work / "held"
            roth_guest._proof(held, selected)
            old = capture.read_json(held / "manifest/shared.json")
            row, context = archive_days._read(frame, _DAY)
            require(envelope.frame_digest(frame) == digest)
            stage = "C548.23"
            tools = archive._tools(None)
            frames, days = commit.references(shared, pins["shared_sha256"], pins["lineage"])
            scratch = work / "candidate"
            scratch.mkdir(mode=0o700)
            with store.writer(scratch):
                commit.copy_frames(shared, scratch, frames, days)
                stage = "C548.24"
                with _paired(proof) as first:
                    tip, key = advance._candidate(work, scratch, old, row, context, tools)
                require(not diagnostic)  # An unexpected success is not a diagnosis.
                stage = "C548.25"
                if proof is not None:
                    proof.check_tip(tip.state)
                candidate = archive._market_result(work, tip, key)
                original = _audit(work, tip, row, context, pins["lineage"], first)
                store.check_day(scratch, _DAY, digest)
                stage = "C548.26"
                with recovery._scratch() as detached:
                    with _paired(proof) as second:
                        replay = archive._rebuild(detached, scratch, key, tip.lineage, tools,
                                                  store.size(scratch, key), scratch)
                    stage = "C548.27"
                    if proof is not None:
                        proof.check_tip(replay.state)
                    result = archive._market_result(detached, replay, key)
                    require(first == second and canonical_json(result) == canonical_json(candidate)
                            and original == _audit(detached, replay, row, context, pins["lineage"], second))
                    new = capture.read_json(detached / "manifest/shared.json")
                    advance._continuity(old, new, _DAY, digest)
                    if evidence or proof is not None:
                        require(envelope.frame_digest(detached / "manifest") == key
                                and log.encode(first) == log.encode(second))
            stage = "C548.29"
        stage = "C548.28"
        require(envelope.frame_digest(frame) == digest and roth_guest._shared(shared, pins) == selected)
        archive._held(root)
        if proof is not None:
            _unapproved()
            if type(proof) is _WatchReplay:
                require(not lexists(work) and not lexists(detached) and proof.completed == 2
                        and [a["rule"] for a in first] == ["unowned-rate", "spin-watch"])
                return _evidence("R567|WATCH|63|60", selected, digest, original[0], key, first)
            require(not lexists(work) and len(first) == 2 and first[1]["rule"] == "spin-identity")
            if evidence:
                require(not lexists(detached) and first[0]["rule"] == "unowned-rate" and first[0]["symbol"] == "ESLT"
                        and first[1] == dict(rule="spin-identity", symbol="FLEX", ex_date="2027-01-04",
                                            prior=proof.prior, current=proof.current))
                status = "R564|DUPLICATE|63|60" if duplicate else expected.status("MATCH").decode("ascii")
                return _evidence(status, selected, digest, original[0], key, first)
            return "MATCH"
        status = _SUCCESS[len(first) - 1]
        if evidence:
            _unapproved()
            require(status == expected)
            return _evidence(status, selected, digest, original[0], key, first)
        return status
    except Exception as failure:
        if diagnostic:
            if stage != "C548.24":
                return b"C553." + stage[-2:].encode("ascii")
            try:
                from . import notices
                require((_substep(failure), _phase(failure)) == ("69", "07") and not lexists(work))
                require((aegis_amendments.screen, getattr(log, "_ordinary_audit", None)) == guards)
                _unapproved()
                archive._held(root)
                require(envelope.frame_digest(frame) == digest and roth_guest._shared(shared, pins) == selected)
                if describe:
                    from . import spin
                    if inventory:
                        return spin.inventory(failure, _comparison)
                    if duplicate:
                        try:
                            return spin.duplicate(failure, _comparison)
                        except spin.DuplicateRefused as refusal:
                            require(type(refusal.stage) is int and 34 <= refusal.stage <= 39)
                            return f"C564.{refusal.stage}".encode("ascii")
                        except rate_rule.Refused:
                            return b"C564.32"
                        except (ValueError, KeyError, TypeError, ArithmeticError):
                            return b"C564.31"
                    return spin.inspect(failure, _comparison)
                return notices.report(failure, _comparison)
            except Exception:
                return b"C553.24"
        if stage in ("C548.24", "C548.26"):
            try:
                return stage + "." + _substep(failure) + "." + _phase(failure)
            except Exception:
                return stage + ".00.00"
        return stage


def rehearse(shared, pins, frame, root, digest):
    """The original status-only host also authenticates the Q533 conflict."""
    return _run(shared, pins, frame, root, digest)


def announcements(shared, pins, frame, root, digest):
    """Only a reproduction of the exact prior refusal can yield scoped public terms."""
    return _run(shared, pins, frame, root, digest, diagnostic=True)


def spin_review(shared, pins, frame, root, digest):
    """One fresh 5.53 reproduction before a conditional, entirely separate scratch replay."""
    try:
        from . import spin

        args = (shared, pins, frame, root, digest)
        guards = aegis_amendments.screen, getattr(log, "_ordinary_audit", None)
        review = _run(*args, diagnostic=True, describe=True)
        if type(review) is bytes and re.fullmatch(rb"C553\.2[0-9]", review):
            return b"C554." + review[-2:]
        require(type(review) is spin.Review)
        if review.proof is None:
            return review.status("HELD")
        require(type(review.proof) is spin.Proof)
        status = _run(*args, proof=review.proof)
        require((aegis_amendments.screen, getattr(log, "_ordinary_audit", None)) == guards)
        if status != "MATCH":
            require(re.fullmatch(r"C548\.2[0-9](?:\.[0-9]{2}\.[0-9]{2})?", status))
            status = "STEP" + status[5:7]
        return review.status(status)
    except Exception:
        return b"C554.30"


def witness(shared, pins, frame, root, digest, *, expected):
    """Return only held proof bytes. The caller must independently verify prior custody."""
    result = _run(shared, pins, frame, root, digest, evidence=True, expected=expected)
    if type(result) is not bytes:
        raise ValueError(result)
    return result


def spin_witness(shared, pins, frame, root, digest, *, expected):
    """Offline only. Require an independently authenticated prior MATCH and a fresh proof."""
    stage = "C557.20"
    try:
        from . import spin

        spin.Review.check_match(expected)
        args = (shared, pins, frame, root, digest)
        guards = aegis_amendments.screen, getattr(log, "_ordinary_audit", None)
        stage = "C557.21"
        review = _run(*args, diagnostic=True, describe=True)
        require(type(review) is spin.Review and type(review.proof) is spin.Proof
                and review.status("MATCH") == expected.encode("ascii"))
        stage = "C557.22"
        result = _run(*args, proof=review.proof, evidence=True, expected=review)
        require(type(result) is bytes and (aegis_amendments.screen, getattr(log, "_ordinary_audit", None)) == guards)
        _unapproved()
        return result
    except Exception:
        raise ValueError(stage) from None


def duplicate_witness(shared, pins, frame, root, digest, *, expected):
    """A fresh comparison tied to one authenticated refusal. Never accept a MATCH here."""
    stage = b"C564.30"
    try:
        from . import spin

        require(type(expected) is str and expected == spin.HELD)
        args = (shared, pins, frame, root, digest)
        guards = aegis_amendments.screen, getattr(log, "_ordinary_audit", None)
        stage = b"C564.31"
        proof = _run(*args, diagnostic=True, describe=True, duplicate=True)
        require((aegis_amendments.screen, getattr(log, "_ordinary_audit", None)) == guards)
        if type(proof) is bytes:
            if proof == b"R564|OTHER" or re.fullmatch(rb"C564\.3[124-9]", proof):
                return proof
            require(re.fullmatch(rb"C553\.2[0-9]", proof))
            return b"C564." + proof[-2:]
        stage = b"C564.32"
        require(type(proof) is spin.Duplicate)
        result = _run(*args, proof=proof, evidence=True, expected=expected, duplicate=True)
        stage = b"C564.33"
        require((aegis_amendments.screen, getattr(log, "_ordinary_audit", None)) == guards)
        _unapproved()
        if type(result) is str:
            require(re.fullmatch(r"C548\.2[0-9](?:\.[0-9]{2}\.[0-9]{2})?", result))
            return b"C564.4" + result[6].encode("ascii")
        require(type(result) is bytes and 0 < len(result) <= 1024 and result.isascii())
        return result
    except Exception:
        return stage


def identity_inventory(shared, pins, frame, root, digest, *, expected):
    """One diagnostic build only. Never replay a candidate or emit witness bytes."""
    stage = b"C565.30"
    try:
        from . import spin

        require(type(expected) is str and expected == spin.HELD)
        guards = aegis_amendments.screen, getattr(log, "_ordinary_audit", None)
        stage = b"C565.31"
        result = _run(shared, pins, frame, root, digest, diagnostic=True, describe=True, inventory=True)
        require((aegis_amendments.screen, getattr(log, "_ordinary_audit", None)) == guards)
        _unapproved()
        require(type(result) is bytes)
        if re.fullmatch(rb"C553\.2[0-9]", result):
            return b"C565." + result[-2:]
        match = re.fullmatch(rb"R565\|2([1-9])\|([01]{32})", result)
        require(match and match[2][:9].index(b"1") + 1 == int(match[1]))
        return result
    except Exception:
        return stage


class _WatchReplay:
    """One private process. Recompute proofs and both economic paths on each build."""

    def __init__(self):
        self.pending = self.reference = None
        self.compared = False
        self.completed = 0
        self.original_compare = log._compare

    def compare(self, _legacy, state, observation, previous, terms, unheld, witnessed):
        from . import watch

        require(not witnessed and self.pending is None and self.completed < 2)
        actual, ref, audit, proof = watch.compare(state, observation, previous, terms, unheld=unheld)
        require(type(proof) is watch.Comparison and proof.day == _DAY and actual is not ref and actual == ref
                and [a["rule"] for a in audit] == ["unowned-rate", "spin-watch"])
        self.pending, self.reference = proof, ref
        witnessed.extend(dict(item) for item in audit)
        return actual, ref, audit

    def economics(self, tip, controller, context, reference, actual, close):
        from copy import deepcopy

        expected = self.original_compare(tip, controller, context, reference, actual, close)
        if tip.reading.next_open != _DAY:
            return expected
        proof = self.pending
        require(not self.compared and proof is not None and reference is self.reference
                and reference.announcements == proof.watches and proof.original.announcements != proof.watches)
        # Also compute the economic result with the original notice untouched.
        # Replace only the exact prior watches already compared at the panel boundary.
        control = deepcopy(controller)
        state, original_close = log.books.advance(tip.state, control, proof.original, context)
        require(state["announcements"] == proof.original.announcements
                and log.serialize(dict(state, announcements=proof.watches)) == actual
                and original_close.model_dump_json() == close.model_dump_json())
        reading = control.advance(original_close)
        log.books.validate(state, control)
        require((log.decision(reading), log._ballot(control, reading)) == expected)
        self.compared = True
        return expected

    def check_tip(self, state):
        require(self.compared and self.pending is not None)
        self.pending.check_tip(state)
        self.pending = self.reference = None
        self.compared = False
        self.completed += 1


def _watch_seed(shared, pins, frame, work, digest):
    """Restore the predecessor without any dated instrument or amount tests."""
    from datetime import timedelta
    from stocker_batch.planning import closing_calendar
    from .rate import _rate_load

    envelope._private(frame)
    require(pins.keys() == {"close", "shared_sha256", "lineage"} and pins["close"] == str(_PRIOR)
            and envelope.frame_digest(frame) == store.pin(digest))
    record, context = _rate_load(frame, _DAY)
    close = closing_calendar(_DAY).session_close(_DAY).to_pydatetime()
    require(record.receipt.captured_at >= close + timedelta(minutes=45)
            and json.loads(context, object_pairs_hook=unique_keys)["schema"] == "aegis-context/5")
    result = archive.restore(shared, pins["shared_sha256"], pins["lineage"], retain=work / "held")
    require(result["status"] == "retained" and result["recovery_hold"] is True
            and result["trading_enabled"] is False and result["books"] == 63 and result["voters"] == 60
            and all(result[k] == v for k, v in pins.items()))


def watch_witness(shared, pins, frame, root, digest, *, expected):
    """Authenticate one held input, independently qualify the generic rule, return no admission."""
    from . import spin

    stage = b"C567.30"
    try:
        require(type(expected) is str and expected == spin.HELD)
        guards = aegis_amendments.screen, getattr(log, "_ordinary_audit", None), log._compare
        stage = b"C567.31"
        proof = _WatchReplay()
        result = _run(shared, pins, frame, root, digest, proof=proof, evidence=True, expected=expected)
        stage = b"C567.32"
        require((aegis_amendments.screen, getattr(log, "_ordinary_audit", None), log._compare) == guards)
        _unapproved()
        if type(result) is str:
            require(re.fullmatch(r"C548\.2[0-9](?:\.[0-9]{2}\.[0-9]{2})?", result))
            return b"C567.4" + result[6].encode("ascii")
        require(proof.completed == 2 and type(result) is bytes and 0 < len(result) <= 1024
                and result.isascii())
        return result
    except Exception:
        return stage
