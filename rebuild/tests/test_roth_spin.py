"""Synthetic dual market panels for the held announcement, comparison and evidence protocols."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_capture import rate_rule, replay, spin
from stocker_batch import aegis_amendments, aegis_journal as log, testudo_collection
from stocker_batch import aegis_reviewed as reviewed
from stocker_batch.planning import PlanningRefused
from stocker_batch.postgres import canonical_json
from test_aegis_amendments import NATIVE
from test_roth_rate_replay import DAY, PRIOR, guest_home, trial
import test_roth_rate_replay as wire
import test_roth_rate_rollover as market


MATCH = b"R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000"
EXPECTED = MATCH.decode("ascii")
HELD = "R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000"
INVENTORY = b"R565|27|00000010010001000000000000000000"
KEY, SID = str(UUID(int=25)), "S24"
FAMILY = "spin_offs"


def _row(**changes):
    return dict(id=str(UUID(int=554)), source_symbol="FLEX", source_cusip="Y2573F102",
                new_symbol="AXM", new_cusip="05460J100", source_rate=Decimal(1), new_rate=Decimal(1),
                record_date="2026-12-21", ex_date="2027-01-04", process_date="2027-01-04",
                payable_date="2027-01-04") | changes


def _watch(row):
    return testudo_collection._announcement(FAMILY, row, row["ex_date"]).model_dump(mode="json")


def _case(patch, *, before=None, after=None):
    assets = market._assets

    def universe():
        rows = assets()
        rows[KEY].update(ticker="FLEX", cusip="Y2573F102")
        return rows

    patch.setattr(market, "_assets", universe)
    tip, _ = market._seed()
    previous = market._terms(PRIOR, "1")
    observation = market._obs(DAY)
    old = _row(new_symbol="AXMVV") if before is None else before
    previous.groups[FAMILY] = [old]
    observation.actions.groups[FAMILY] = [_row() if after is None else after]
    tip.state["announcements"] = {KEY: [_watch(old)]}
    return tip.state, observation, previous


def install_spin(trial, patch):
    """Also exercise the seven authenticated modules inside the Linux guest loader."""
    case = _case(patch)
    state, obs, previous = case
    original, advance = replay.review, log.books.advance
    trial.audits = []

    def fresh(*args):
        # The reused transfer fixture checks that the current candidate uses
        # the very same directory as the strict reader, even on a second build.
        assert all(not path.exists() for path in trial.scratch)
        result = original(*args)
        trial.scratch.insert(0, trial.scratch.pop())
        return result

    def books(before, controller, cross, context):
        result, close = advance(before, controller, cross, context)
        result.update(assets=cross.assets, identities=cross.identities, announcements=cross.announcements)
        for portfolio in result["books"].values():
            portfolio.book.entries = portfolio.book.claims = portfolio.book.pending = ()
        return result, close

    def build(root, row, context, parent, _case):
        work = root / "replay"
        work.mkdir(mode=0o700)
        for name in ("history", "context"):
            (work / name).mkdir(mode=0o700)
        prior = log.Verified(state, NS(next_open=DAY), parent)
        helpers = [wire.am.Helper(DAY - wire.timedelta(days=i+1), 61) for i in range(60)]
        reading = wire.am.Reading(DAY, market.MON, 60, 0, False, False, False, .55, .55, 100., 0.)
        controller = NS(helpers=helpers, advance=lambda _: reading)
        current = replace(obs, receipt_sha256=row[1], digest=row[2])
        tip = log.append(work, prior, controller, current, previous, context,
                         lambda *a: (None, None, NATIVE), unheld=market._absence)
        entry = json.loads(log.read(work / "history" / f"{DAY}.json"))
        trial.audits.append(entry["action_reviews"])
        return tip

    patch.setattr(log.books, "advance", books)
    patch.setattr(replay, "rate_screen", rate_rule.rate_screen)
    patch.setattr(replay, "review", fresh)
    patch.setattr(wire, "_append", build)
    return case


def install_duplicate(trial, monkeypatch, *, old_cusip="Y2573F102"):
    state, obs, previous = case = install_spin(trial, monkeypatch)
    old = _row(new_symbol="FLEX", new_cusip=old_cusip)
    previous.groups[FAMILY] = [old]
    state["announcements"][KEY] = [_watch(old)]
    obs.actions.groups[FAMILY] = [_row(new_symbol="AXMVV")]
    return case


def _inspect(case, terms=NATIVE):
    with pytest.raises(PlanningRefused) as caught:
        replay._comparison(*case, terms, market._absence, [])
    return spin.inspect(caught.value, replay._comparison)


def test_matching_spin_requires_two_cold_builds_and_existing_paths_stay_held(trial, monkeypatch, capsys):
    state, obs, previous = original = install_spin(trial, monkeypatch)
    before = deepcopy(original)
    assert replay.rehearse(*trial.args) == "C548.24.69.07"
    assert replay.announcements(*trial.args) == b"R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other"
    with pytest.raises(ValueError, match="C548.24.69.07"):
        replay.witness(*trial.args, expected=wire.TWO)
    assert replay.spin_review(*trial.args) == MATCH
    assert trial.stages == ["strict", "build"] * 5 + ["restore"]
    assert trial.advances == ["build", "build", "restore", "restore"]
    assert all(not path.exists() for path in trial.scratch)
    old = state["announcements"][KEY][0]
    current = _watch(obs.actions.groups[FAMILY][0])
    assert trial.audits == [[replay._expected(previous, obs.actions), dict(
        rule="spin-identity", symbol="FLEX", ex_date="2027-01-04", prior=old["fingerprint"],
        current=current["fingerprint"])]] * 2
    assert aegis_amendments.screen is trial.original and original == before
    assert capsys.readouterr() == ("", "")


def test_ex_date_uses_new_terms_once_and_old_or_missing_terms_still_block(monkeypatch):
    case = _case(monkeypatch)
    state, obs, prior = case
    proof = _inspect(case).proof
    actual, reference, audit = proof.compare(replay._comparison, *case, NATIVE, market._absence, [])
    assert actual == reference and len(audit) == 2
    assert prior.groups[FAMILY][0]["new_symbol"] == "AXMVV"
    assert actual.announcements == {KEY: [_watch(_row())]}
    checkpoint = dict(state, session=str(DAY), assets=actual.assets, identities=actual.identities,
                      prices={r["sid"]: r["raw"] for r in actual.assets.values()}, announcements=actual.announcements)
    proof.check_tip(checkpoint)
    current = market._obs(market.MON)
    for rows in ([], [_row(new_symbol="AXMVV")], [_row(new_rate=Decimal("2"))]):
        current.actions.groups[FAMILY] = rows
        with pytest.raises(PlanningRefused) as changed:
            aegis_amendments.screen(checkpoint, current, obs.actions, NATIVE)
        assert changed.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
    current.actions.groups[FAMILY] = [_row()]
    panel, reference, audit = aegis_amendments.screen(checkpoint, current, obs.actions, NATIVE)
    assert reference is None and audit == [] and not panel.announcements
    assert panel.assets[KEY]["raw"] == 192. and not panel.events and not panel.payments


@pytest.mark.parametrize("field", ["new_symbol", "source_cusip", "new_cusip"])
@pytest.mark.parametrize("absence", ["missing", None, ""])
def test_single_completion_requires_an_independent_link(monkeypatch, field, absence):
    old = _row()
    if absence == "missing":
        del old[field]
    else:
        old[field] = absence
    case = _case(monkeypatch, before=old)
    summary = _inspect(case)
    assert summary.proof is not None
    actual, reference, _ = summary.proof.compare(replay._comparison, *case, NATIVE, market._absence, [])
    assert actual == reference and actual.announcements[KEY] == [_watch(_row())]


@pytest.mark.parametrize("fault", [
    dict(new_symbol="FLEXV"), dict(new_symbol="OTHER"), dict(new_cusip="594918104"),
    dict(source_cusip="594918104"), dict(source_symbol="FLEXV"), dict(source_rate=Decimal("1.0")),
    dict(source_rate=1), dict(source_rate=True), dict(source_rate="1"), dict(source_rate=Decimal("2")),
    dict(unexpected="private"), dict(new_symbol=None, new_cusip=None),
], ids=["flexv", "other-child", "child-code", "parent-code", "parent-name", "scale",
        "integer", "boolean", "text", "rate", "extra", "no-child-link"])
def test_mismatched_typed_terms_cannot_be_completed(monkeypatch, fault):
    case = _case(monkeypatch, before=_row(new_symbol="AXMVV") | fault)
    result = _inspect(case)
    assert result.proof is None and result.status("HELD").startswith(b"R554|HELD|")
    assert b"private" not in result.status("HELD")


def test_unrecognized_child_is_held_without_second_run(trial, monkeypatch, capsys):
    _, obs, _ = install_spin(trial, monkeypatch)
    obs.actions.groups[FAMILY][0]["new_symbol"] = "OTHER"
    assert replay.spin_review(*trial.args) == b"R554|HELD|FYWY11DDDDM|FYOY11DDDDM|001000000000"
    assert trial.stages == ["strict", "build"] and trial.audits == [] and trial.advances == []
    assert all(not path.exists() for path in trial.scratch)
    assert aegis_amendments.screen is trial.original and capsys.readouterr() == ("", "")


def test_conditional_status_requires_exactly_the_proved_changes(monkeypatch):
    result = _inspect(_case(monkeypatch))
    for status in ("MATCH", "STEP24"):
        for wrong in (dict(old="FYVY11DDDDM"), dict(old="FYMN11DDDDM", changes="001100000000"),
                      dict(new="FYWY11DDDDM"), dict(new="FYAY11DDDDD", changes="001000000010"),
                      dict(changes="000100000000"), dict(changes="001000000001")):
            with pytest.raises(ValueError):
                replace(result, **wrong).status(status)


@pytest.mark.parametrize("field,value", [
    ("new_rate", Decimal("2")), ("payable_date", "2027-01-05"), ("record_date", "2026-12-20"),
    ("process_date", "2026-12-31"), ("ex_date", "2027-01-05"), ("id", str(UUID(int=3))),
])
def test_a_different_original_notice_cannot_be_explained_by_this_review(trial, monkeypatch, field, value):
    _, obs, _ = install_spin(trial, monkeypatch)
    obs.actions.groups[FAMILY][0][field] = value
    assert replay.spin_review(*trial.args) == b"C554.24"
    assert trial.stages == ["strict", "build"]


@pytest.mark.parametrize("fault", [
    "rights", "companion", "alias", "unresolved", "prior", "duplicate", "directory",
    "holding", "entry", "claim", "issuer", "child", "cross", "watch", "mutate",
])
def test_identity_or_exposure_disagreement_stops_comparison(monkeypatch, fault):
    case = _case(monkeypatch)
    state, obs, previous = case
    review = _inspect(case)
    proof = review.proof
    assert proof is not None
    calls = []
    if fault == "rights":
        state["receivables"] = {"claim": dict(sid=SID, ticker="FLEX", cusip="Y2573F102",
                                               family="cash_dividends", effective="2026-12-22")}
        with pytest.raises(ValueError):
            proof.check_tip(dict(state, announcements={KEY: [_watch(_row())]}))
    elif fault == "companion":
        obs.actions.groups[FAMILY].append(_row(id=str(UUID(int=555))))
    elif fault == "alias":
        state["identities"] = {"alias": dict(state["assets"][KEY], ticker="OTHER", sid="OTHER", cusip=None)}
    elif fault == "unresolved":
        state["assets"][KEY]["issuer"] = "UNRESOLVED:" + KEY
    elif fault == "prior":
        state["announcements"].clear()
    elif fault == "duplicate":
        state["announcements"][KEY] *= 2
    elif fault == "directory":
        state["assets"][KEY].pop("cusip")
    elif fault in ("holding", "entry", "claim"):
        uid = list(state["books"])[-1]
        p = state["books"][uid]
        name = {"holding": "holdings", "entry": "entries", "claim": "claims"}[fault]
        book = p.book.model_copy(update={name: (NS(security_id=SID),)})
        state["books"][uid] = p.model_copy(update={"book": book})
        with pytest.raises(ValueError):
            proof.check_tip(dict(state, announcements={KEY: [_watch(_row())]}))
    elif fault == "issuer":
        state["assets"][KEY]["issuer_conflict"] = "OTHER"
    elif fault == "child":
        state["assets"][str(UUID(int=7))]["cusip"] = "05460J100"
    else:
        inspect = spin.inspect

        def changed(*args, **kwargs):
            actual, reference, audit = rate_rule.rate_screen(*args, **kwargs)
            calls.append(args[1] is obs)
            if fault == "watch":
                actual.announcements.clear()
                reference.announcements.clear()
            elif fault == "mutate" and args[1] is not obs:
                previous.groups[FAMILY][0]["new_symbol"] = "AXM"
            elif args[1] is not obs:
                actual.quotes.pop(SID)
                reference.quotes.pop(SID)
            return actual, reference, audit

        # Apply only to independently rebuilt results, not to the strict refusal trace.
        def inject(*args):
            result = inspect(*args)
            monkeypatch.setattr(replay, "rate_screen", changed)
            return result

        monkeypatch.setattr(spin, "inspect", inject)
    with pytest.raises(ValueError):
        proof.compare(replay._comparison, *case, NATIVE, market._absence, [])
    if fault in ("cross", "watch", "mutate"):
        assert calls == [True, False]


@pytest.mark.parametrize("fault,stage", [
    ("baseline", "24"), ("missing-book", "25"), ("changed-state", "27"), ("different-epoch", "27"),
    ("changed-source", "28"), ("changed-frame", "28"),
])
def test_failed_conditional_replay_never_reports_a_match(trial, monkeypatch, capsys, fault, stage):
    install_spin(trial, monkeypatch)
    trial.fault = fault
    assert replay.spin_review(*trial.args) == MATCH.replace(b"MATCH", b"STEP" + stage.encode())
    assert all(not path.exists() for path in trial.scratch)
    assert aegis_amendments.screen is trial.original and capsys.readouterr() == ("", "")


def _refused(trial, expected, capsys, stage):
    with pytest.raises(ValueError) as error:
        replay.spin_witness(*trial.args, expected=expected)
    assert error.value.args == (f"C557.{stage}",) and error.value.__suppress_context__
    assert capsys.readouterr() == ("", "")
    assert aegis_amendments.screen is trial.original
    assert all(not folder.exists() for folder in trial.scratch)


@pytest.mark.parametrize("wrong", [
    None, MATCH, "R548.TWO.63.60", "C554.20", EXPECTED.replace("MATCH", "HELD"),
    EXPECTED.replace("MATCH", "STEP24"), EXPECTED.replace("FYWY", "FYVY"),
    EXPECTED.replace("FYWY", "FYAY"), EXPECTED.replace("0010", "0001"), EXPECTED + "\n",
    EXPECTED + "|extra", EXPECTED.replace("R554", "R557"), EXPECTED + "０", "x" * 129,
])
def test_refuse_unrelated_status_before_work(trial, capsys, wrong):
    _refused(trial, wrong, capsys, 20)
    assert trial.stages == []


@pytest.mark.parametrize("fault", ["different-match", "held", "unrelated", "approved"])
def test_fresh_diagnosis_must_match(trial, monkeypatch, capsys, fault):
    _, observation, _ = install_spin(trial, monkeypatch)
    expected = EXPECTED
    if fault == "different-match":
        # Well-formed child ticker completion with a known CUSIP, different prior.
        expected = expected.replace("FYWY", "FYMY")
        spin.Review.check_match(expected)
    elif fault == "held":
        observation.actions.groups["spin_offs"][0]["new_symbol"] = "OTHER"
    elif fault == "unrelated":
        trial.report = "unrelated"
    else:
        monkeypatch.setattr(reviewed, "CLOSES", (object(),))
    _refused(trial, expected, capsys, 21)
    assert not trial.advances and not trial.audits
    assert trial.stages == {"approved": [], "unrelated": ["strict"]}.get(fault, ["strict", "build"])


@pytest.mark.parametrize("fault", ["baseline", "missing-book", "changed-state", "different-epoch",
                                   "changed-frame", "changed-source", "approval", "hold", "cleanup",
                                   "other-fingerprint", "wrong-symbol", "reordered"])
def test_no_evidence_if_either_build_or_final_check_disagrees(trial, monkeypatch, capsys, fault):
    install_spin(trial, monkeypatch)
    if fault in ("approval", "hold", "cleanup"):
        def after():
            if not trial.audits:
                return
            if fault == "approval":
                monkeypatch.setattr(reviewed, "CLOSES", (object(),))
            elif fault == "hold":
                log.write(trial.args[3] / "HOLD", b"changed", cache=True)
            else:
                raise OSError("private cleanup detail")

        wire._after_cleanup(trial, monkeypatch, after)
    elif fault in ("other-fingerprint", "wrong-symbol"):
        compare = spin.Proof.compare

        def drift(self, comparison, state, observation, previous, terms, unheld, witnessed):
            result = compare(self, comparison, state, observation, previous, terms, unheld, witnessed)
            # Identical corrupted audits in both rebuilds cannot override the independent proof.
            change = dict(current="a" * 64) if fault == "other-fingerprint" else dict(symbol="OTHER")
            for rows in witnessed, result[2]:
                rows[1].update(change)
            return result

        monkeypatch.setattr(spin.Proof, "compare", drift)
    elif fault == "reordered":
        encode = log.encode

        def rearrange(value):
            if isinstance(value, dict) and "action_reviews" in value:
                rows = [dict(reversed(list(row.items()))) for row in value["action_reviews"]]
                value = dict(value, action_reviews=rows)
            return encode(value)

        monkeypatch.setattr(log, "encode", rearrange)
    else:
        trial.fault = fault
    _refused(trial, EXPECTED, capsys, 22)
    if fault in ("approval", "hold", "cleanup", "other-fingerprint", "wrong-symbol", "reordered"):
        assert len(trial.audits) == 2


def test_plain_cash_and_spin_evidence_cannot_cross(trial, monkeypatch, capsys):
    install_spin(trial, monkeypatch)
    with pytest.raises(ValueError, match=r"^C548\.20$"):
        replay.witness(*trial.args, expected=EXPECTED)
    assert trial.stages == []
    proof = replay.spin_witness(*trial.args, expected=EXPECTED)
    assert trial.stages == ["strict", "build", "strict", "build", "restore"]
    assert trial.audits[0] == trial.audits[1] and len(trial.audits) == 2
    assert len(proof) <= 1024 and proof.isascii() and proof == canonical_json(json.loads(proof))
    assert json.loads(proof)["reviews"] == log.digest(log.encode(trial.audits[0]))
    assert reviewed.CLOSES == () and aegis_amendments.screen is trial.original
    assert capsys.readouterr() == ("", "")


def _listing(obs, symbol="AXMVV", *, status="excluded", composite=None):
    uid = UUID(int=564)
    asset = market.figi.Identity(asset_id=uid, ticker=symbol, exchange="NASDAQ")
    decision = market.figi.Decision(status=status, composite=composite)
    obs.catalog.entries[uid] = market.figi_cache.Entry(asset, DAY, decision, PRIOR)


def install_inventory(trial, patch):
    state, obs, previous = install_duplicate(trial, patch)
    _listing(obs, "FLEXV", composite=state["assets"][KEY]["figi"][0])
    return state, obs, previous


def test_duplicate_is_private_and_reproved_on_each_independent_build(trial, monkeypatch, capsys):
    _, obs, previous = case = install_duplicate(trial, monkeypatch)
    _listing(obs)
    before = deepcopy(case)
    for wrong in (EXPECTED, HELD.encode(), HELD + "\n", HELD.replace("FO", "FY"), "R564|DUPLICATE|63|60"):
        assert replay.duplicate_witness(*trial.args, expected=wrong) == b"C564.30"
    _refused(trial, HELD, capsys, 20)
    assert trial.stages == []
    assert replay.spin_review(*trial.args) == HELD.encode()
    checked, prove = [], spin.duplicate

    def observe(*args):
        checked.append(trial.stages[-1])
        return prove(*args)

    monkeypatch.setattr(spin, "duplicate", observe)
    proof = replay.duplicate_witness(*trial.args, expected=HELD)
    assert proof.isascii() and len(proof) <= 1024 and proof == canonical_json(json.loads(proof))
    assert json.loads(proof)["result"] == "R564|DUPLICATE|63|60"
    assert checked == ["build", "build", "restore"] and case == before
    assert trial.stages == ["strict", "build"] * 3 + ["restore"]
    assert trial.advances == ["build", "build", "restore", "restore"]
    old, new = (cap.groups[FAMILY][0] for cap in (previous, obs.actions))
    assert trial.audits == [[replay._expected(previous, obs.actions), dict(
        rule="spin-identity", symbol="FLEX", ex_date="2027-01-04",
        prior=_watch(old)["fingerprint"], current=_watch(new)["fingerprint"])]] * 2
    assert all(not path.exists() for path in trial.scratch)
    assert reviewed.CLOSES == () and aegis_amendments.screen is trial.original
    assert capsys.readouterr() == ("", "")


def test_unrelated_identifier_has_identical_prior_refusal_but_no_conditional_run(trial, monkeypatch, capsys):
    install_duplicate(trial, monkeypatch, old_cusip="594918104")
    assert replay.spin_review(*trial.args) == HELD.encode()
    assert replay.duplicate_witness(*trial.args, expected=HELD) == b"R564|OTHER"
    assert trial.stages == ["strict", "build"] * 2 and not trial.advances and not trial.audits
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("fault,stage", [
    ("ordinary", 31), ("parent", 31), ("ticker", 31), ("extra", 31), ("rates", 31), ("invalid", 31),
    ("alias", 32), ("flexv", 34), ("eligible", 34), ("directory", 35), ("overlap", 36), ("asset", 37),
    ("pending", 38), ("rights", 38), ("entries", 31), ("claims", 31), ("holdings", 31), ("watch", 31),
    ("repeated", 39),
])
def test_duplicate_cannot_excuse_other_changes_or_exposure(trial, monkeypatch, fault, stage):
    state, obs, previous = (install_spin if fault == "ordinary" else install_duplicate)(trial, monkeypatch)
    old, new = (cap.groups[FAMILY][0] for cap in (previous, obs.actions))
    if fault == "parent":
        old["source_cusip"] = new["source_cusip"] = "594918104"
    elif fault == "ticker":
        new["new_symbol"] = "AXM"
    elif fault == "extra":
        old["extra"] = new["extra"] = "private"
    elif fault == "rates":
        old["source_rate"] = new["source_rate"] = 1
    elif fault == "invalid":
        old["new_cusip"] = "Y2573F103"
    elif fault == "alias":
        _listing(obs, composite=state["assets"][KEY]["figi"][0])
    elif fault == "flexv":
        _listing(obs, "FLEXV")
    elif fault == "eligible":
        _listing(obs, status="eligible")
    elif fault == "directory":
        monkeypatch.setitem(NATIVE, "cusips", {str(UUID(int=564)): "05460J100"})
    elif fault == "overlap":
        for cap in previous, obs.actions:
            cap.groups[FAMILY].append(_row(id=str(UUID(int=565))))
    elif fault == "asset":
        state["assets"][KEY]["cusip"] = "594918104"
    elif fault == "rights":
        state["receivables"] = {"claim": dict(sid="other", ticker="AXMVV", cusip="05460J100",
                                               family="cash_dividends", effective="2026-12-22")}
    elif fault in ("pending", "entries", "claims", "holdings"):
        key = list(state["books"])[-1]
        item = state["books"][key]
        book = item.book.model_copy(update={fault: (NS(security_id="S1"), NS(security_id=SID))})
        state["books"][key] = item.model_copy(update={"book": book})
    state["announcements"][KEY] = [] if fault == "watch" else [_watch(old)]
    if fault == "repeated":
        state["announcements"][KEY] *= 2
    assert replay.duplicate_witness(*trial.args, expected=HELD) == f"C564.{stage}".encode("ascii")
    assert trial.stages == ["strict", "build"] and not trial.advances and not trial.audits


@pytest.mark.parametrize("fault,stage", [
    ("baseline", b"44"), ("missing-book", b"45"), ("changed-state", b"47"),
    ("different-epoch", b"47"), ("changed-source", b"48"), ("changed-frame", b"48"),
])
def test_duplicate_refuses_changed_evidence_and_removes_scratch(trial, monkeypatch, capsys, fault, stage):
    install_duplicate(trial, monkeypatch)
    trial.fault = fault
    assert replay.duplicate_witness(*trial.args, expected=HELD) == b"C564." + stage
    assert all(not path.exists() for path in trial.scratch)
    assert aegis_amendments.screen is trial.original and capsys.readouterr() == ("", "")


def test_duplicate_retains_when_issued_notice_and_holds_regular_way_ticker(monkeypatch):
    case = _case(monkeypatch, before=_row(new_symbol="FLEX", new_cusip="Y2573F102"),
                 after=_row(new_symbol="AXMVV"))
    state, obs, previous = case
    with pytest.raises(PlanningRefused) as refused:
        replay._comparison(*case, NATIVE, market._absence, [])
    proof = spin.duplicate(refused.value, replay._comparison)
    actual, reference, _ = proof.compare(replay._comparison, *case, NATIVE, market._absence, [])
    assert actual == reference and actual.announcements == {KEY: [_watch(_row(new_symbol="AXMVV"))]}
    checkpoint = dict(state, session=str(DAY), assets=actual.assets, identities=actual.identities,
                      prices={r["sid"]: r["raw"] for r in actual.assets.values()}, announcements=actual.announcements)
    proof.check_tip(checkpoint)
    with pytest.raises(ValueError):
        spin.reconstruct(state, obs, previous, NATIVE, unheld=market._absence, match=EXPECTED)
    current = market._obs(market.MON)
    current.actions.groups[FAMILY] = [_row(new_symbol="AXM")]
    with pytest.raises(PlanningRefused) as changed:
        aegis_amendments.screen(checkpoint, current, obs.actions, NATIVE)
    assert changed.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"


def test_identity_inventory_reproduces_only_the_typed_refusal(trial, monkeypatch, capsys):
    case = install_inventory(trial, monkeypatch)
    before = deepcopy(case)
    for wrong in (HELD.encode(), HELD + "\n", EXPECTED, "C564.32", "R564|DUPLICATE|63|60"):
        assert replay.identity_inventory(*trial.args, expected=wrong) == b"C565.30"
    assert trial.stages == []
    assert replay.duplicate_witness(*trial.args, expected=HELD) == b"C564.32"
    assert replay.identity_inventory(*trial.args, expected=HELD) == INVENTORY
    assert trial.stages == ["strict", "build"] * 2 and not trial.advances and not trial.audits
    assert case == before and all(not path.exists() for path in trial.scratch)
    assert reviewed.CLOSES == () and aegis_amendments.screen is trial.original
    assert capsys.readouterr() == ("", "")


def test_inventory_reports_independent_simultaneous_findings(trial, monkeypatch):
    state, obs, previous = install_inventory(trial, monkeypatch)
    del state["assets"][KEY]["cusip"]
    monkeypatch.setitem(NATIVE, "cusips", {str(UUID(int=565)): "05460J100"})
    state["receivables"] = {"right": dict(sid="other", ticker="AXMVV", cusip="05460J100",
                                           family="cash_dividends", effective="2026-12-22")}
    state["announcements"][KEY] *= 2
    for cap in previous, obs.actions:
        cap.groups[FAMILY].append(_row(id=str(UUID(int=565))))
    result = replay.identity_inventory(*trial.args, expected=HELD)
    assert result.startswith(b"R565|23|") and len(result) == 40
    assert [i for i, bit in enumerate(result[8:], 1) if bit == ord("1")] == [3, 7, 10, 14, 18, 22, 23, 28, 29]
    assert trial.stages == ["strict", "build"] and not trial.advances and not trial.audits


@pytest.mark.parametrize("fault", ["match", "duplicate", "other", "changed", "catalog", "reason", "flags"])
def test_inventory_never_converts_inconclusive_evidence_into_findings(trial, monkeypatch, capsys, fault):
    if fault == "match":
        install_spin(trial, monkeypatch)
    elif fault in ("duplicate", "other"):
        install_duplicate(trial, monkeypatch, old_cusip="594918104" if fault == "other" else "Y2573F102")
    else:
        state, obs, previous = install_inventory(trial, monkeypatch)
        if fault == "changed":
            obs.actions.groups[FAMILY][0]["new_symbol"] = "AXM"
        elif fault == "catalog":
            state["assets"][KEY]["cusip"] = "594918104"
        elif fault == "reason":
            def unrelated(*args):
                raise rate_rule.Refused(rate_rule.Refusal.OWNERSHIP)

            monkeypatch.setattr(spin, "_protected", unrelated)
        else:
            monkeypatch.setattr(spin, "_flags", lambda *args: (True,) * 32)
    assert replay.identity_inventory(*trial.args, expected=HELD) == b"C565.24"
    assert trial.stages == ["strict", "build"] and not trial.advances and not trial.audits
    assert all(not path.exists() for path in trial.scratch) and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("result", [
    b"R565|27|" + b"0" * 32, b"R565|27|" + b"1" * 32, INVENTORY + b"\n", INVENTORY[:-1],
    INVENTORY.replace(b"|27|", b"|20|"), b"R564|OTHER", b'{"private":"data"}',
])
def test_inventory_output_has_a_fixed_alphabet_and_matching_first_refusal(trial, monkeypatch, result):
    monkeypatch.setattr(replay, "_run", lambda *args, **kwargs: result)
    assert replay.identity_inventory(*trial.args, expected=HELD) == b"C565.31"
