"""Disposable frames and actual journal comparison. No host, collector or provider."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import shutil
from types import SimpleNamespace as NS

import pytest

from aegis_backup import archive, archive_days, archive_store as store, capture, envelope
from aegis_capture import replay as probe
from stocker_batch import aegis_amendments, aegis_journal as log, aegis_max as am, rc1_actions
from stocker_batch import aegis_reviewed as reviewed
from stocker_batch.postgres import canonical_json
from test_aegis_roth_guest import guest_home
from test_roth_advance import _frame


DAY = date(2026, 12, 31)
PRIOR = date(2026, 12, 30)
REPORT = "R540|1|0.832|XXX|2027-01-04|CHANGED|NO|NO"


def _actions(amount):
    item = dict(id="synthetic", symbol="ESLT", ex_date="2026-12-21", payable_date="2027-01-04",
                rate=Decimal(amount))
    return NS(groups={"cash_dividends": [item]})


def _state(day, count=63):
    lot = NS(book=NS(holdings=()), model_dump=lambda **k: dict(synthetic=True))
    return dict(session=str(day), context=dict(session=str(day)), assets={},
                books={str(i): lot for i in range(count)})


def _append(root, row, context, parent, case):
    # Keep the real dual-controller journal, including comparison of all book
    # state, close, ballot and decision. Stub only the synthetic model inputs.
    work = root / "replay"
    work.mkdir(mode=0o700)
    for name in ("history", "context"):
        (work / name).mkdir(mode=0o700)
    prior = log.Verified(_state(PRIOR), NS(next_open=DAY), parent)
    helpers = [am.Helper(DAY - timedelta(days=i+1), 61) for i in range(60)]
    reading = am.Reading(DAY, date(2027, 1, 4), 60, 0, False, False, False, .55, .55, 100., 0.)
    controller = NS(helpers=helpers, advance=lambda _: reading)
    obs = NS(receipt=NS(session=DAY, version="rc1-daily-1"), receipt_sha256=row[1], digest=row[2],
             actions=_actions("0.832"))
    before = _actions("1")
    if getattr(case, "dual", False):
        extra = dict(id="other", symbol="OTHER", foreign=True, special=False, rate=Decimal("1.2"))
        before.groups["cash_dividends"].append(extra)
        obs.actions.groups["cash_dividends"].append(dict(extra, special=True))
    return log.append(work, prior, controller, obs, before, context, lambda *a: (None, None))


@pytest.fixture
def trial(guest_home, monkeypatch, tmp_path):
    """Use actual private store, previous manifest, selection and restored journal proof."""
    g = guest_home
    root = g.shared.parent
    log.write(root / "HOLD", archive.HOLD)
    frame = _frame(root / "day", DAY)
    digest = envelope.frame_digest(frame)
    original = aegis_amendments.screen
    case = NS(args=(g.shared, g.pins, frame, root, digest), report=REPORT, fault=None, stages=[], advances=[],
              original=original, scratch=[])
    monkeypatch.setattr(capture, "BIN", tmp_path)
    monkeypatch.setattr(archive, "_reserve", lambda *a: None)
    monkeypatch.setattr(archive_days, "_check", lambda *a: None)
    monkeypatch.setattr(probe.advance.aegis_context, "_clock", lambda: datetime(2027, 1, 6, 22, tzinfo=UTC))
    monkeypatch.setattr(log, "market_context", lambda *a: NS(rate_asof=PRIOR, rise_bp=0))
    monkeypatch.setattr(log.books, "validate", lambda *a: None)

    def prior(shared, pins, files, work, pin):
        assert (shared, pins, files, pin) == (g.shared, g.pins, frame, digest)
        assert aegis_amendments.screen is original
        case.stages.append("strict")
        shutil.copytree(g.original, work / "held")
        case.scratch.append(work)
        return case.report

    def rate(state, observation, previous, terms, *, unheld):
        assert case.stages[-1] in ("build", "restore")
        case.stages.append("dual")
        cross = NS(assets={})
        def fingerprint(source):
            return rc1_actions.fingerprint("cash_dividends", source.groups["cash_dividends"][0])
        audit = dict(rule="unowned-rate", symbol="ESLT", ex_date="2026-12-21",
                     prior=fingerprint(previous), current=fingerprint(observation.actions))
        if case.fault == "wrong-review":
            audit["prior"] = audit["current"]
        if case.fault == "mutate":
            observation.actions.groups["cash_dividends"][0]["rate"] = Decimal("0.8320")
        if case.fault == "private":
            raise RuntimeError("private details")
        reference = deepcopy(cross)
        if case.fault == "diverged":
            reference.assets["unrelated"] = 1
        reviews = [audit]
        if getattr(case, "dual", False):
            if case.fault == "mutated-pair":
                for source in previous, observation.actions:
                    source.groups["cash_dividends"][1]["rate"] = Decimal("1.3")

            def other(source):
                return rc1_actions.fingerprint("cash_dividends", source.groups["cash_dividends"][1])
            reviews.append(dict(rule="foreign-special", symbol="OTHER",
                                prior=other(previous), current=other(observation.actions)))
            if case.fault == "duplicate":
                reviews.append(reviews[1])
            if case.fault == "wrong-symbol":
                reviews[1]["symbol"] = "ESLT"
            if case.fault == "substitution":
                reviews[1]["prior"] = reviews[1]["current"]
            if case.fault == "changed-review" and len(case.scratch) == 2:
                reviews.pop()
        return cross, None if case.fault == "no-reference" else reference, reviews

    def books(*args):
        case.advances.append(case.stages[-1])
        state = _state(DAY, 62 if case.fault == "missing-book" else 63)
        if case.fault == "baseline" and len(case.advances) == 2:
            state["second_path_only"] = True
        close = am.Close(session=DAY, op=50000., nav=50000., gap=1., safe=1., dam=0., green=1.,
                         stops=0, spy=.01, vol=0., l20=.01, l40=.01, spy_index=1., rates=False, helpers={})
        return state, close

    def build(work, selected, old, row, context, tools):
        case.stages.append("build")
        assert tools == tmp_path and selected != g.shared and work == case.scratch[0]
        assert not any(selected.glob("*.verified.json"))
        tip = _append(work, row, context, old["lineage"], case)
        receipt = deepcopy(old)
        receipt.update(close=str(DAY), lineage=tip.lineage)
        receipt["strategy"]["history"][str(DAY)] = tip.lineage
        day_pin = store.put(selected, frame, day=DAY)
        receipt["market"]["days"].append(dict(session=str(DAY), sha256=day_pin))
        if case.fault == "rewrite":
            receipt["strategy"]["history"][str(PRIOR)] = "f"*64
        if case.fault == "different-epoch":
            # Keep both journal entries identical. Only the prefix check can
            # catch a replacement seed that produced the same terminal state.
            assert receipt["epoch"] != day_pin
            receipt["epoch"] = day_pin
        manifest = work / "manifest"
        manifest.mkdir(mode=0o700)
        log.write(manifest / "shared.json", canonical_json(receipt))
        return tip, store.put(selected, manifest)

    def restore(detached, selected, key, lineage, tools, size, destination):
        assert detached not in case.scratch and selected == destination and tools == tmp_path
        assert store.size(selected, key) == size
        case.scratch.append(detached)
        case.stages.append("restore")
        manifest = probe.commit.manifest(detached, selected, key, lineage)
        store.open_into(selected, manifest["market"]["days"][-1]["sha256"], detached / "day")
        row, context = archive_days._read(detached / "day", DAY)
        tip = _append(detached, row, context, manifest["strategy"]["history"][str(PRIOR)], case)
        if case.fault == "changed-state":
            tip.state["later"] = True
        if case.fault == "changed-frame":
            (frame / "context.json").write_bytes(b"untrusted")
        if case.fault == "changed-source":
            log.write(g.shared / "extra", b"untrusted")
        return tip

    monkeypatch.setattr(probe, "review", prior)
    monkeypatch.setattr(probe, "rate_screen", rate)
    monkeypatch.setattr(log.books, "advance", books)
    monkeypatch.setattr(probe.advance, "_candidate", build)
    monkeypatch.setattr(archive, "_rebuild", restore)
    return case


def _run(trial):
    result = probe.rehearse(*trial.args)
    assert aegis_amendments.screen is trial.original
    assert all(not path.exists() for path in trial.scratch)
    return result


def test_private_rehearsal_checks_both_dual_paths_and_discards_artifacts(trial, capsys):
    shared, _, frame, _, digest = trial.args
    prior = {p.name: p.read_bytes() for p in shared.iterdir()}
    assert _run(trial) == "R548.ONE.63.60"
    assert trial.stages == ["strict", "build", "dual", "restore", "dual"]
    assert trial.advances == ["dual"] * 4
    assert prior == {p.name: p.read_bytes() for p in shared.iterdir()} and envelope.frame_digest(frame) == digest
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("changed", ["1.0", "0.823", "USD", "2027-01-05", "EQUAL", "UNKNOWN", "YES"])
def test_exact_original_facts_must_be_reproduced_before_the_override(trial, changed):
    field = ["1.0", "0.823", "USD", "2027-01-05", "EQUAL", "UNKNOWN", "YES"].index(changed) + 1
    tokens = REPORT.split("|")
    tokens[field] = changed
    trial.report = "|".join(tokens)
    assert _run(trial) == "C548.21" and trial.stages == ["strict"]


@pytest.mark.parametrize("fault,stage", [
    ("wrong-review", 24), ("no-reference", 24), ("private", 24), ("mutate", 24), ("baseline", 24),
    ("diverged", 24),
    ("missing-book", 25), ("rewrite", 27), ("changed-state", 27), ("changed-source", 28), ("changed-frame", 28),
    ("different-epoch", 27),
])
def test_any_disagreement_is_held_and_silent(trial, capsys, fault, stage):
    trial.fault = fault
    suffix = (".56.00" if fault == "baseline" else ".37.01") if stage == 24 else ""
    assert _run(trial) == f"C548.{stage}{suffix}"
    assert capsys.readouterr() == ("", "")


def test_journal_must_have_only_the_new_review(trial, monkeypatch):
    monkeypatch.setattr(log, "_renames", lambda *a: [dict(rule="unexpected")])
    assert _run(trial) == "C548.25"


@pytest.mark.parametrize("code,changed", [("24", "_candidate"), ("26", "_rebuild")])
def test_opaque_failure_never_attests_or_leaks(trial, monkeypatch, capsys, code, changed):
    target = probe.advance if code == "24" else archive

    def unexpected(*a, **kw):
        raise RuntimeError("R548.ONE.63.60|private")

    monkeypatch.setattr(target, changed, unexpected)
    # A substituted function is not the reviewed operation.
    assert _run(trial) == f"C548.{code}.00.00"
    assert capsys.readouterr() == ("", "")


def test_classifier_failure_has_an_independent_fixed_fallback(trial, monkeypatch):
    trial.fault = "private"
    monkeypatch.setattr(probe, "_substep", lambda exc: 1 / 0)
    assert _run(trial) == "C548.24.00.00"


def test_outer_cleanup_failure_after_two_matching_builds_is_still_held(trial, monkeypatch):
    from contextlib import contextmanager

    scratch = probe.recovery._scratch

    @contextmanager
    def interrupted():
        with scratch() as folder:
            yield folder
        if folder == trial.scratch[0]:
            raise OSError("private cleanup detail")

    monkeypatch.setattr(probe.recovery, "_scratch", interrupted)
    assert _run(trial) == "C548.29"
    assert trial.advances == ["dual"] * 4


def test_unknown_payload_cannot_supply_diagnostic_text():
    assert probe._substep(ValueError("C548.24.14")) == "00"
    assert probe._substep(probe.rate_rule.Refused("private")) == "00"
    for step in probe.rate_rule.Refusal:
        assert probe._substep(probe.rate_rule.Refused(step)) == step.value


@pytest.mark.parametrize("which", ["build", "restore"])
def test_failure_keeps_its_private_build_stage_and_fixed_guard(which, trial, monkeypatch):
    original = probe.rate_screen

    def rate(*a, **kw):
        if trial.stages[-1] == which:
            raise probe.rate_rule.Refused(probe.rate_rule.Refusal.OWNERSHIP)
        return original(*a, **kw)

    monkeypatch.setattr(probe, "rate_screen", rate)
    assert _run(trial) == ("C548.24.30.01" if which == "build" else "C548.26.30.01")


def test_prior_path_and_original_screen_survive_missing_rehearsal(monkeypatch):
    def original(*args, **kwargs):
        return "normal"
    monkeypatch.setattr(aegis_amendments, "screen", original)
    with pytest.raises(ValueError):
        with probe._paired():
            assert aegis_amendments.screen({}, NS(receipt=NS(session=PRIOR)), None, {}) == "normal"
    assert aegis_amendments.screen is original


def test_duplicate_rehearsal_stops_before_second_comparison(trial):
    state = _state(PRIOR)
    obs = NS(receipt=NS(session=DAY), actions=_actions("0.832"))
    trial.stages.append("build")
    with probe._paired() as witnessed:
        aegis_amendments.screen(state, obs, _actions("1"), {})
        with pytest.raises(ValueError):
            aegis_amendments.screen(state, obs, _actions("1"), {})
        assert len(witnessed) == 1
    assert trial.stages == ["build", "dual"]
    assert aegis_amendments.screen is trial.original


def test_two_verified_reviews_survive_independent_restore(trial, capsys):
    trial.dual = True
    assert _run(trial) == "R548.TWO.63.60"
    assert trial.stages == ["strict", "build", "dual", "restore", "dual"]
    assert trial.advances == ["dual"] * 4
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("fault,code", [
    ("duplicate", "C548.24.37.01"), ("substitution", "C548.24.37.01"),
    ("mutated-pair", "C548.24.37.01"),
    ("wrong-symbol", "C548.24.93.09"), ("changed-review", "C548.27"),
])
def test_extra_reviews_are_exact_and_identical_on_restart(trial, fault, code):
    trial.dual = True
    trial.fault = fault
    assert _run(trial) == code


def test_disjoint_window_audit_binds_new_id_and_ex_date():
    prior = _actions("1")
    prior.end = DAY
    current = _actions("0.832")
    current.end = date(2027, 1, 5)
    new = dict(id="extra", foreign=True, symbol="OTHER", ex_date="2026-12-16", process_date="2027-01-04")
    current.groups["cash_dividends"].append(new)
    review = dict(rule="unowned-window", symbol="OTHER", ex_date=new["ex_date"],
                  current=rc1_actions.fingerprint("cash_dividends", new))
    assert probe._additional(prior, current, review) == review
    prior.groups["cash_dividends"].append(new)
    with pytest.raises(ValueError):
        probe._additional(prior, current, review)


def test_two_distinct_action_refusals_cannot_share_the_same_code():
    from stocker_batch import testudo_collection
    from stocker_batch.planning import PlanningRefused
    from test_aegis_amendments import _cash, _capture

    row = _cash(1, "2026-12-21", "2027-01-04")
    old = _capture(PRIOR, [row, _cash(2, str(DAY), "2027-01-04")])
    current = _capture(DAY, [dict(row, rate=Decimal(".832"))])
    with pytest.raises(PlanningRefused) as overlap:
        testudo_collection.check_earlier(PRIOR, {"T0"}, set(), current, old)
    with pytest.raises(PlanningRefused) as announcement:
        testudo_collection.check_announced(PRIOR, DAY, {"T0"}, set(), current, old)
    assert probe._substep(overlap.value) == "68"
    assert probe._substep(announcement.value) == "69"


def test_date_override_requires_actual_journal_module(monkeypatch):
    monkeypatch.setattr(probe.cold, "ledger", NS())
    with pytest.raises(ValueError):
        with probe._paired():
            pytest.fail("unrelated module")


ONE, TWO = "R548.ONE.63.60", "R548.TWO.63.60"


def test_witness_requires_intact_unapproved_guest(monkeypatch):
    monkeypatch.setattr(probe, "log", NS())  # Original guest has neither policy component.
    probe._unapproved()
    for partial in (NS(_ordinary_audit=log._ordinary_audit), NS(aegis_reviewed=reviewed),
                    NS(aegis_reviewed=NS(CLOSES=[]), _ordinary_audit=log._ordinary_audit)):
        monkeypatch.setattr(probe, "log", partial)
        with pytest.raises(ValueError):
            probe._unapproved()


def _witness(trial, expected, *, changed=()):
    _, pins, _, root, _ = trial.args
    prior, check = deepcopy(pins), log._ordinary_audit

    def inventory():
        return {p.relative_to(root): None if p.is_dir() else p.read_bytes()
                for p in root.rglob("*") if p not in changed}

    protected = inventory()
    try:
        return probe.witness(*trial.args, expected=expected)
    finally:
        assert prior == pins and inventory() == protected
        assert aegis_amendments.screen is trial.original and log._ordinary_audit is check
        assert all(not path.exists() for path in trial.scratch)


def _refused(trial, expected, capsys, *, changed=()):
    with pytest.raises(ValueError, match=r"^C548\.\d\d(?:\.\d\d\.\d\d)?$") as error:
        _witness(trial, expected, changed=changed)
    exc = error.value
    assert exc.args == (str(exc),) and exc.__cause__ is None
    assert exc.__context__ is None or exc.__suppress_context__
    assert capsys.readouterr() == ("", "")
    return str(exc)


@pytest.mark.parametrize("expected", [ONE, TWO], ids=["single", "paired"])
def test_witness_binds_both_histories_and_only_the_nine_pins(trial, monkeypatch, capsys, expected):
    trial.dual = expected == TWO
    _, pins, frame, _, digest = trial.args
    captured = []

    def observe(operation):
        def wrapper(root, *args):
            result = operation(root, *args)
            captured.append(((root / f"replay/history/{DAY}.json").read_bytes(),
                             envelope.frame_digest(root / "manifest")))
            return result
        return wrapper

    monkeypatch.setattr(probe.advance, "_candidate", observe(probe.advance._candidate))
    monkeypatch.setattr(archive, "_rebuild", observe(archive._rebuild))
    assert reviewed.CLOSES == ()
    raw = _witness(trial, expected)
    assert type(raw) is bytes and raw.isascii() and len(raw) <= 1024
    assert reviewed.CLOSES == () and capsys.readouterr() == ("", "")
    assert trial.stages == ["strict", "build", "dual", "restore", "dual"]
    assert trial.advances == ["dual"] * 4 and len(captured) == 2 and captured[0] == captured[1]
    entry, new_shared = captured[0]
    rows = json.loads(entry)["action_reviews"]
    assert [row["rule"] for row in rows] == (["unowned-rate", "foreign-special"] if trial.dual else ["unowned-rate"])
    ordered = json.dumps(rows, separators=(",", ":")).encode("ascii")
    assert ordered in entry and ordered != canonical_json(rows)
    day = json.loads((frame / "day.json").read_bytes())
    values = dict(prior_shared=pins["shared_sha256"], previous=pins["lineage"], frame=digest,
                  receipt=day["receipt_sha256"], observation=day["digest"],
                  supplement=sha256((frame / "context.json").read_bytes()).hexdigest(),
                  reviews=sha256(ordered).hexdigest(), lineage=sha256(entry).hexdigest(), shared_sha256=new_shared)
    assert values["previous"] != values["lineage"] and values["prior_shared"] != new_shared
    assert all(len(pin) == 64 and pin == bytes.fromhex(pin).hex() and int(pin, 16) for pin in values.values())
    assert raw == canonical_json(dict(values, admitted=False, held=True, trading=False, books=63, voters=60,
                                      close=str(DAY), format="aegis-held-review/1", result=expected))


def test_witness_rejects_unrelated_expected_result_before_work(trial, capsys):
    with pytest.raises(TypeError):
        probe.witness(*trial.args)
    with pytest.raises(TypeError):
        probe.witness(*trial.args, ONE)
    for invalid in (None, 1, [], ONE.encode(), ONE + "\n", "R548.ONE.64.60", "C548.29", "R546.OK.63.60"):
        assert _refused(trial, invalid, capsys) == "C548.20"
    assert not trial.stages and not trial.scratch


@pytest.mark.parametrize("expected", [ONE, TWO])
def test_witness_cannot_change_the_number_of_reviews(trial, capsys, expected):
    trial.dual = expected == ONE
    _refused(trial, expected, capsys)
    assert trial.stages[:3] == ["strict", "build", "dual"]


@pytest.mark.parametrize("fault", ["changed-source", "changed-frame", "changed-state", "changed-review",
                                    "diverged", "private", "mutated-pair", "different-epoch", "missing-book"])
def test_witness_refuses_disagreement_and_preserves_privacy(trial, capsys, fault):
    trial.fault, trial.dual = fault, True
    shared, _, frame, _, _ = trial.args
    changed = {"changed-source": (shared / "extra",), "changed-frame": (frame / "context.json",)}
    _refused(trial, TWO, capsys, changed=changed.get(fault, ()))
    assert trial.stages[:3] == ["strict", "build", "dual"]


def test_witness_refuses_reordered_members_even_if_both_entries_match(trial, monkeypatch, capsys):
    encode, reordered = log.encode, []

    def reorder(value):
        if isinstance(value, dict) and "action_reviews" in value:
            entries = [dict(reversed(list(row.items()))) for row in value["action_reviews"]]
            assert entries == value["action_reviews"] and encode(entries) != encode(value["action_reviews"])
            reordered.append(True)
            value = dict(value, action_reviews=entries)
        return encode(value)

    trial.dual = True
    monkeypatch.setattr(log, "encode", reorder)
    _refused(trial, TWO, capsys)
    assert reordered


def _after_cleanup(trial, monkeypatch, action):
    scratch = probe.recovery._scratch

    @contextmanager
    def after():
        with scratch() as folder:
            yield folder
        if folder == trial.scratch[0]:
            action()

    monkeypatch.setattr(probe.recovery, "_scratch", after)


@pytest.mark.parametrize("when", ["before", "after"])
def test_witness_refuses_approval_changes(trial, monkeypatch, capsys, when):
    def approve():
        # Even an unrelated date makes this an already admitted release.
        monkeypatch.setattr(reviewed, "CLOSES", (reviewed.Close(PRIOR, *("d" * 64 for _ in range(6))),))

    if when == "before":
        approve()
    else:
        _after_cleanup(trial, monkeypatch, approve)
    _refused(trial, ONE, capsys)
    assert trial.advances == ([] if when == "before" else ["dual"] * 4)


def test_witness_discards_success_on_late_cleanup_failure(trial, monkeypatch, capsys):
    def fail():
        raise OSError("private cleanup detail")

    _after_cleanup(trial, monkeypatch, fail)
    _refused(trial, ONE, capsys)
    assert trial.advances == ["dual"] * 4


@pytest.mark.parametrize("name", ["HOLD", "day/context.json", "shared/extra"])
def test_witness_rechecks_custody_after_cleanup(trial, monkeypatch, capsys, name):
    path = trial.args[3] / name
    _after_cleanup(trial, monkeypatch, lambda: log.write(path, b"changed", cache=True))
    _refused(trial, ONE, capsys, changed=(path,))
    assert trial.advances == ["dual"] * 4


@pytest.mark.parametrize("fault", ["zero", "malformed", "same-shared", "same-lineage", "reordered"])
def test_witness_encoder_requires_fresh_well_formed_pins_and_exact_order(fault):
    review = dict(rule="unowned-rate", symbol="ESLT", ex_date="2026-12-21", prior="a"*64, current="b"*64)
    entry = log.encode(dict(receipt="c"*64, observation="d"*64, supplement="e"*64, action_reviews=[review]))
    old = dict(shared_sha256="1"*64, lineage="2"*64)
    frame, key, witnessed = "3"*64, "4"*64, [review]
    assert probe._evidence(ONE, old, frame, entry, key, witnessed)
    if fault == "zero":
        frame = "0"*64
    elif fault == "malformed":
        key = "F"*64
    elif fault == "same-shared":
        key = old["shared_sha256"]
    elif fault == "same-lineage":
        old["lineage"] = sha256(entry).hexdigest()
    else:
        witnessed = [dict(reversed(list(review.items())))]
        assert witnessed == [review] and log.encode(witnessed) != log.encode([review])
    with pytest.raises(ValueError):
        probe._evidence(ONE, old, frame, entry, key, witnessed)
