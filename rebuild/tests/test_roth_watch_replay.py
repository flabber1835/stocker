"""Joint generic replay through a private synthetic archive and detached journal."""

from dataclasses import replace
import json
from types import SimpleNamespace as NS

import pytest

from aegis_capture import replay, spin
from stocker_batch import aegis_amendments, aegis_journal as log
from test_roth_rate_replay import DAY, guest_home, trial
import test_roth_rate_replay as wire
from test_roth_watch import _case, _tip


def _install(trial, patch):
    case = _case(cash=True)
    prior, original = replay.review, log.books.advance
    trial.audits = []

    def seed(*args):
        # The fixture provides its own fully synthetic predecessor. Do not
        # substitute the rule, journal, evidence encoder, or restore checks.
        assert prior(*args) == wire.REPORT

    def books(before, controller, cross, context):
        result, close = original(before, controller, cross, context)
        result.update(_tip(case, cross))
        result["context"] = dict(session=str(DAY))
        if trial.fault == "old-only" and cross.announcements == before["announcements"]:
            result["levels"] = [0.1]
        if trial.fault == "new-leader":
            result["prices"][case.state["assets"][case.peer]["sid"]] = 123.
        return result, close

    def build(root, row, context, parent, _case):
        work = root / "replay"
        for name in ("history", "context"):
            (work / name).mkdir(mode=0o700, parents=True)
        tip = log.Verified(case.state, NS(next_open=DAY), parent)
        helpers = [wire.am.Helper(DAY - wire.timedelta(days=i+1), 61) for i in range(60)]
        reading = wire.am.Reading(DAY, wire.date(2027, 1, 4), 60, 0, False, False, False, .55, .55, 100., 0.)
        controller = NS(helpers=helpers, advance=lambda _: reading)
        current = replace(case.obs, receipt_sha256=row[1], digest=row[2])

        def unheld(day, sid, name):
            if trial.fault == "detached" and trial.stages[-1] == "restore":
                return False
            return name in (case.new["source_symbol"], "ESLT")

        result = log.append(work, tip, controller, current, case.previous, context,
                            lambda *a: (None, None, case.terms), unheld=unheld)
        event = json.loads(log.read(work / "history" / f"{DAY}.json"))
        trial.audits.append(event["action_reviews"])
        return result

    patch.setattr(replay, "_watch_seed", seed)
    patch.setattr(log.books, "advance", books)
    patch.setattr(wire, "_append", build)
    return case


def _run(trial, expected=spin.HELD):
    original = log._compare, log._ordinary_audit, aegis_amendments.screen
    result = replay.watch_witness(*trial.args, expected=expected)
    assert original == (log._compare, log._ordinary_audit, aegis_amendments.screen)
    assert all(not path.exists() for path in trial.scratch)
    assert replay.log.aegis_reviewed.CLOSES == ()
    return result


def test_generic_replay_checks_unmodified_economics_on_both_builds(trial, monkeypatch, capsys):
    case = _install(trial, monkeypatch)
    report = json.loads(_run(trial))
    assert report["result"] == "R567|WATCH|63|60"
    assert report["held"] is True and report["admitted"] is report["trading"] is False
    assert trial.stages == ["strict", "build", "restore"]
    assert trial.advances == ["build"] * 3 + ["restore"] * 3
    first, second = trial.audits
    assert first == second and log.digest(log.encode(first)) == report["reviews"]
    assert [r["rule"] for r in first] == ["unowned-rate", "spin-watch"]
    assert first[1]["symbol"] == case.old["source_symbol"]
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("fault,code", [
    ("old-only", 44), ("new-leader", 45), ("detached", 46), ("changed-state", 47),
    ("changed-frame", 48), ("changed-source", 48), ("rewrite", 47),
])
def test_no_witness_on_disagreement(trial, monkeypatch, fault, code, capsys):
    _install(trial, monkeypatch)
    trial.fault = fault
    assert _run(trial) == f"C567.{code}".encode()
    assert capsys.readouterr() == ("", "")


def test_generic_review_cannot_start_from_a_different_receipt(trial, monkeypatch):
    _install(trial, monkeypatch)
    assert _run(trial, "MATCH") == b"C567.30"
    assert not trial.stages
