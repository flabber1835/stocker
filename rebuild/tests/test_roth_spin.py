"""Synthetic dual market panels behind a disposable 5.53/5.54 transfer."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_capture import rate_rule, replay, spin
from stocker_batch import aegis_amendments, aegis_journal as log, testudo_collection
from stocker_batch.planning import PlanningRefused
from test_aegis_amendments import NATIVE
from test_roth_rate_replay import DAY, PRIOR, guest_home, trial
import test_roth_rate_replay as wire
import test_roth_rate_rollover as market


MATCH = b"R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000"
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
            portfolio.book.entries = portfolio.book.claims = ()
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
