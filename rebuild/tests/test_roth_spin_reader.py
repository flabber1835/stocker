"""Native cold and cached review of a synthetic ESLT/FLEX pair. No approved dates."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
import sys
from types import SimpleNamespace
from uuid import UUID

import pytest

from aegis_capture import rate_rule, replay, spin
from stocker_batch import aegis_journal as log, aegis_reviewed as reviewed
from stocker_batch.planning import PlanningRefused
from test_aegis_amendments import NATIVE
from test_roth_announcements import _row as unrelated
import test_roth_rate_rollover as market
from test_roth_spin import EXPECTED, KEY, SID, _case, _inspect


DAY = market.DEC
BODY = str(DAY).encode()


@pytest.fixture
def pair(monkeypatch, tmp_path):
    assert reviewed.CLOSES == ()
    assets = market._assets

    def declining():
        rows = assets()
        flex = rows[KEY]
        flex["closes"] = [flex["raw"] + (253 - i) * .25 for i in range(254)]
        return rows

    monkeypatch.setattr(market, "_assets", declining)
    state, obs, previous = case = _case(monkeypatch)
    tip, controller = market._seed()
    tip = replace(tip, state=state)
    # Obtain independent synthetic pins from the original held build.
    with replay._paired(_inspect(case).proof) as audit:
        _, entry, _ = log.transition(tip, deepcopy(controller), obs, previous, BODY, market._decode,
                                     unheld=market._absence)
    pin = reviewed.SpinClose(DAY, tip.lineage, obs.receipt_sha256, obs.digest, log.digest(BODY),
                             log.digest(log.encode(audit)), log.digest(entry), match=EXPECTED)
    for name in ("history", "context"):
        (tmp_path / name).mkdir(mode=0o700)
    return pin, audit, tip, controller, obs, previous


def test_native_pair_requires_the_original_conflict_and_exact_inputs(pair, monkeypatch):
    pin, expected, tip, _, obs, previous = pair
    args = tip.state, obs, previous, NATIVE
    before = deepcopy(args)
    actual, reference, audit, proof = pin.compare(*args, unheld=market._absence)
    assert actual == reference and actual is not reference and audit == expected
    assert args == before and proof.event == UUID(int=554)
    for wrong in (None, EXPECTED.encode(), EXPECTED + "\n", EXPECTED.replace("MATCH", "HELD"),
                  EXPECTED.replace("0010", "0001"), EXPECTED.replace("FYWY", "FYMY")):
        with pytest.raises(ValueError):
            replace(pin, match=wrong).compare(*args, unheld=market._absence)
    with pytest.raises(ValueError):
        pin.compare(*args, unheld=None)
    with pytest.raises(ValueError):
        pin.compare(*args, unheld=lambda *_: False)
    wrong_cash = deepcopy(obs)
    wrong_cash.actions.groups["cash_dividends"][0]["rate"] = Decimal("0.833")
    with pytest.raises(ValueError):
        pin.compare(tip.state, wrong_cash, previous, NATIVE, unheld=market._absence)
    original = rate_rule.rate_screen

    def no_conflict(state, observation, prior, terms, **kwargs):
        if observation is obs and prior is previous:
            return actual, reference, expected[:1]
        return original(state, observation, prior, terms, **kwargs)

    monkeypatch.setattr(rate_rule, "rate_screen", no_conflict)
    with pytest.raises(ValueError):
        pin.compare(*args, unheld=market._absence)


def test_second_announcement_conflict_survives_the_flex_substitution(pair, monkeypatch):
    pin, _, tip, _, obs, previous = pair
    previous.groups["cash_dividends"].append(unrelated())
    obs.actions.groups["cash_dividends"].append(unrelated(rate=Decimal(".25")))
    compare = spin.Proof.panels
    reached = []

    def observe(proof, *args):
        reached.append(proof.event)
        return compare(proof, *args)

    monkeypatch.setattr(spin.Proof, "panels", observe)
    with pytest.raises(PlanningRefused) as failure:
        pin.compare(tip.state, obs, previous, NATIVE, unheld=market._absence)
    assert reached == [UUID(int=554)]
    assert failure.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"


def test_reserved_pair_cannot_be_changed_even_with_matching_hashes(pair):
    pin, audit, *_ = pair
    cash, notice = audit
    pin.outcome(audit, pin.reviews, pin.lineage)
    for wrong in ([], [cash], [notice], [notice, cash], [cash, notice, notice],
                  [dict(cash, symbol="OTHER"), notice], [cash, dict(notice, rule="foreign-special")],
                  [cash, dict(notice, extra=True)], [cash, dict(notice, prior=notice["current"])],
                  [cash, dict(notice, current="0" * 64)], [cash, dict(notice, ex_date=str(DAY))],
                  [cash, dict(notice, symbol="OTHER")]):
        forged = replace(pin, reviews=log.digest(log.encode(wrong)))
        with pytest.raises(ValueError):
            forged.outcome(wrong, forged.reviews, forged.lineage)
    with pytest.raises(ValueError):
        pin.outcome(audit, pin.reviews, "f" * 64)


@pytest.mark.parametrize("fault", ["watch", "entry"])
def test_post_book_check_precedes_controller_and_writes(pair, tmp_path, monkeypatch, fault):
    pin, _, tip, controller, obs, previous = pair
    monkeypatch.setattr(reviewed, "CLOSES", (pin,))
    check, seen = spin.Proof.check_tip, []

    def changed(proof, state):
        check(proof, state)
        seen.append(state["session"])
        if fault == "watch":
            return check(proof, dict(state, announcements={}))
        books = state["books"].copy()
        key = next(iter(books))
        book = books[key].book.model_copy(update=dict(entries=(SimpleNamespace(security_id=SID),)))
        books[key] = books[key].model_copy(update=dict(book=book))
        check(proof, dict(state, books=books))

    monkeypatch.setattr(spin.Proof, "check_tip", changed)
    with pytest.raises(ValueError):
        log.append(tmp_path, tip, controller, obs, previous, BODY, market._decode, unheld=market._absence)
    assert seen == [str(DAY)] and controller.native.session == market.PRIOR
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_warm_restart_requires_helper_and_rejects_unapproved_spin_alone(pair, tmp_path, monkeypatch):
    pin, audit, tip, controller, obs, previous = pair

    def restart():
        return log.restore(tmp_path, b"", tip.lineage, deepcopy(controller), None,
                           {DAY: obs.receipt_sha256}, {DAY: obs.digest}, repair=False)

    with monkeypatch.context() as patch:
        patch.setattr(reviewed, "CLOSES", (pin,))
        log.append(tmp_path, tip, deepcopy(controller), obs, previous, BODY, market._decode, unheld=market._absence)
        assert restart().lineage == pin.lineage
        patch.setitem(sys.modules, "aegis_capture.spin", None)
        with pytest.raises(ImportError):
            restart()
    path, cache = tmp_path / f"history/{DAY}.json", tmp_path / "latest.gz"
    raw = log.encode(dict(json.loads(log.read(path)), action_reviews=audit[1:]))
    log.write(path, raw, cache=True)
    log.write(cache, log.digest(raw).encode() + log.read(cache)[64:], cache=True)
    with pytest.raises(ValueError):
        restart()
