"""Synthetic complete native journal, with no installed release or broker."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import gzip
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_capture import replay, watch
from deploy import aegis_cold_journal as cold, aegis_daily as daily
from stocker_batch import aegis_journal as log, rc1_actions
from stocker_batch.planning import PlanningRefused
import test_roth_rate_rollover as market
from test_roth_rate_rollover import PRIOR, DEC, MON
from test_roth_watch import _case


def _absent(*a, **kw):
    return True


def _sample(*, cash=True, due=MON):
    c = _case(cash=cash)
    for row in (c.old, c.new):
        row.update(ex_date=str(due), process_date=str(due), payable_date=str(due))
    assets = market._assets()
    for key in (c.parent, c.child, c.peer):
        item = deepcopy(c.state["assets"][key])
        item["figi"] = [f"BBG{UUID(key).int + n:09d}" for n in (0, 1000)]
        assets[key] = item
    for key in (c.peer, c.child):
        item = assets[key]
        item.update(closes=[None] * 251 + item["closes"][-3:], dollars=[0.] * 17 + [10e6] * 3,
                    issuer="UNRESOLVED:" + key)
    # Parent leaves yesterday's leaders naturally. No related name is eligible to enter.
    assets[c.parent]["dollars"] = [230e6] + [10e6] * 19
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(market, "_assets", lambda: deepcopy(assets))
        tip, controller = market._seed()
        for key in (c.peer, c.child):
            del tip.state["prices"][assets[key]["sid"]]
        tip.state["announcements"] = {c.parent: [watch._watch(c.old)]}
        days = {}
        for day in (DEC, MON, MON + timedelta(days=1)):
            obs = market._obs(day, "0.832" if cash else None)
            obs.actions.groups["spin_offs"] = [c.new.copy()]
            raw = json.dumps(obs.actions.groups, default=rc1_actions._encode).encode()
            days[day] = replace(obs, digest=log.digest(raw))
    return NS(c=c, tip=replace(tip, comparisons=()), controller=controller, days=days)


def _next(f, tip, prior):
    day = tip.reading.next_open
    return log.transition(tip, f.controller, f.days[day], prior, str(day).encode(), market._decode, unheld=_absent)


def _build(tmp_path, monkeypatch, f):
    contexts = tmp_path / "source"
    contexts.mkdir(mode=0o700)
    tmp_path.chmod(0o700)
    for day in f.days:
        log.write(contexts / f"{day}.json", str(day).encode())
    seed = gzip.compress(log.serialize(f.tip.state))
    actions = json.dumps(dict(session=str(PRIOR), groups=f.c.previous.groups),
                         default=rc1_actions._encode).encode()
    anchor = log.digest(log.encode([log.VERSION, daily.aegis_max.FROZEN, log.digest(seed), log.digest(actions)]))
    monkeypatch.setattr(cold.pins, "_ANCHOR", anchor)
    monkeypatch.setattr(daily, "FIRST", PRIOR)
    initial = NS(session=PRIOR, next_open=DEC)
    monkeypatch.setattr(daily.aegis_max, "checked", lambda _: (deepcopy(f.controller), initial))
    monkeypatch.setattr(daily.aegis_context, "decode", market._decode)
    monkeypatch.setattr(daily.aegis_ownership, "proof", _absent)
    monkeypatch.setattr(daily.testudo_ingest, "sessions", lambda _: {d: o.receipt_sha256 for d, o in f.days.items()})
    monkeypatch.setattr(daily.testudo_ingest, "lookup", lambda _, day: f.days[day])

    def execute(sql):
        if sql == "SHOW transaction_read_only":
            return NS(fetchone=lambda: ("on",))
        assert sql == "SELECT session, digest FROM testudo_evidence.days"
        return [(d, o.digest) for d, o in f.days.items()]

    db = NS(read_only=True, autocommit=True, execute=execute)

    def build(name):
        return cold.build(tmp_path / name, db, None, seed, actions, contexts, max(f.days))[0]

    return build, anchor


def test_native_cold_replay_matches_held_journal_and_carries_risk(tmp_path, monkeypatch):
    f = _sample()
    build, anchor = _build(tmp_path, monkeypatch, f)
    # Original private path. Recompute against the same authenticated native terms.
    proof = replay._WatchReplay()
    with replay._paired(proof) as audit:
        old, entry, checkpoint = _next(deepcopy(f), replace(f.tip, lineage=anchor, comparisons=None), f.c.previous)
    proof.check_tip(old.state)
    assert [r["rule"] for r in audit] == ["unowned-rate", "spin-watch"]
    first = build("first")
    second = build("second")
    assert first.lineage == second.lineage and first.pending is second.pending is None
    assert log.serialize(first.state) == log.serialize(second.state)
    assert len(first.state["books"]) == 64 and first.reading.voters == 60
    for folder in ("first", "second"):
        root = tmp_path / folder
        assert log.read(root / f"history/{DEC}.json") == entry
        assert json.loads(entry)["checkpoint"] == log.digest(checkpoint)
        assert first.comparisons == ((DEC, old.lineage, log.digest(log.encode(audit))),)
        with pytest.raises(ValueError):
            log.restore(root, b"", anchor, deepcopy(f.controller), None,
                        {d: o.receipt_sha256 for d, o in f.days.items()},
                        {d: o.digest for d, o in f.days.items()}, repair=False)
    monkeypatch.setattr(daily.aegis_ownership, "proof", lambda *a, **kw: False)
    with pytest.raises(ValueError):
        build("invalid")
    assert not (tmp_path / "invalid").exists()


def test_unowned_rate_without_spin_requires_native_reconstruction():
    tip, controller = market._seed()
    obs, prior = market._obs(DEC), market._terms(PRIOR, "1")
    args = controller, obs, prior, str(DEC).encode(), market._decode
    with pytest.raises(PlanningRefused):
        log.transition(tip, *args, unheld=market._absence)
    updated, entry, _ = log.transition(replace(tip, comparisons=()), *args, unheld=market._absence)
    assert updated.pending is None and updated.lineage == log.digest(entry)
    assert [r["rule"] for r in json.loads(entry)["action_reviews"]] == ["unowned-rate"]


def test_automatic_warning_survives_growth_to_64_books_before_due():
    f = _sample(cash=False, due=MON + timedelta(days=1))
    first, entry, _ = _next(f, f.tip, f.c.previous)
    assert [r["rule"] for r in json.loads(entry)["action_reviews"]] == ["spin-watch"]
    second, _, _ = _next(f, first, f.days[DEC].actions)
    assert first.pending == second.pending and len(second.state["books"]) == 64
    final, _, _ = _next(f, second, f.days[MON].actions)
    assert final.pending is None and not final.state["announcements"]


def test_new_comparison_after_month_change_checks_all_64_books():
    f = _sample(cash=False, due=MON + timedelta(days=2))
    # Keep the unrelated source a leader but outside the twenty formation picks
    # until the revision arrives on the second trading day of the new month.
    asset = f.tip.state["assets"][f.c.parent]
    asset["dollars"] = [8e6, 8e6, 240e6] + [7e6] * 17
    asset["closes"] = [asset["raw"] + (253 - i) * .25 for i in range(254)]
    f.tip.state["assets"][str(UUID(int=25))]["dollars"] = [11e6] * 20
    tip, previous = f.tip, f.c.previous
    for day in (DEC, MON):
        f.days[day].actions.groups["spin_offs"] = [f.c.old]
        tip, _, _ = _next(f, tip, previous)
        previous = f.days[day].actions
    assert len(tip.state["books"]) == 64 and not tip.comparisons
    assert tip.state["assets"][f.c.parent]["sid"] in tip.state["prices"]
    corrected, _, _ = _next(f, tip, previous)
    assert len(corrected.state["books"]) == 64 and corrected.pending is not None


def test_private_rate_comparison_still_reports_its_original_announcement_conflict():
    f = _sample()
    with pytest.raises(PlanningRefused) as refusal, replay._paired():
        _next(f, f.tip, f.c.previous)
    assert refusal.value.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT"
    assert f.controller.native.session == PRIOR


@pytest.mark.parametrize("fault", ["third-state", "third-vote", "post-leader", "audit-order",
                                   "audit-agreement", "rate-agreement"])
def test_independent_disagreement_stops_before_actual_election(monkeypatch, fault):
    f = _sample()
    advance, ballot, compare = log.books.advance, log._ballot, watch.compare
    third = []

    def altered(state, controller, cross, context):
        result, close = advance(state, controller, cross, context)
        if cross.announcements == state["announcements"]:
            third.append(controller)
            if fault == "third-state":
                result["delayed"]["phantom"] = "2027-01-04"
        elif fault == "post-leader":
            row = result["assets"][f.c.peer]
            result["prices"][row["sid"]] = row["closes"][-1]
        return result, close

    def votes(controller, reading):
        result = ballot(controller, reading)
        if fault == "third-vote" and third and controller is third[0]:
            key = next(iter(result))
            result[key] = not result[key]
        return result

    def damaged(*a, **kw):
        actual, reference, rows, proof = compare(*a, **kw)
        if fault == "audit-order":
            rows.reverse()
        if fault == "audit-agreement":
            rows[-1]["current"] = "f" * 64
        if fault == "rate-agreement":
            rows[0]["current"] = "e" * 64
        return actual, reference, rows, proof

    monkeypatch.setattr(log.books, "advance", altered)
    monkeypatch.setattr(log, "_ballot", votes)
    monkeypatch.setattr(watch, "compare", damaged)
    with pytest.raises(ValueError):
        _next(f, f.tip, f.c.previous)
    assert f.controller.native.session == PRIOR
    if fault.startswith("third"):
        assert len(third) == 1


@pytest.mark.parametrize("fault", ["lost", "amended", "prior-lost", "collateral", "leader", "position", "reset"])
def test_due_day_cannot_silently_drop_a_warning(monkeypatch, fault):
    f = _sample(cash=False)
    first, _, _ = _next(f, f.tip, f.c.previous)
    assert first.pending is not None
    if fault == "lost":
        f.days[MON].actions.groups["spin_offs"].clear()
    if fault == "amended":
        f.days[MON].actions.groups["spin_offs"][0]["new_rate"] *= 2
    if fault == "prior-lost":
        f.days[DEC].actions.groups["spin_offs"].clear()
    if fault == "collateral":
        f.days[MON].actions.groups["spin_offs"].append(dict(f.c.new, id=str(UUID(int=1293))))
    advance = log.books.advance

    def altered(*a):
        state, close = advance(*a)
        peer = state["assets"][f.c.peer]
        if fault == "leader":
            state["prices"][peer["sid"]] = peer["closes"][-1]
        if fault == "position":
            extra = state["books"][str(MON)]
            prior, *rest = extra.book.entries
            added = prior.model_copy(update={"security_id": peer["sid"], "issuer_id": peer["issuer"]})
            changed = extra.book.model_copy(update={"entries": (added, *rest)})
            state["books"][str(MON)] = extra.model_copy(update={"book": changed})
        if fault == "reset":
            state["assets"][f.c.parent]["closes"][-2] = 100.
        return state, close

    monkeypatch.setattr(log.books, "advance", altered)
    with pytest.raises(ValueError):
        _next(f, first, f.days[DEC].actions)
    assert f.controller.native.session == DEC


@pytest.mark.parametrize("fault", ["entry", "reviews", "tail", "day", "copied", "duplicate"])
def test_no_cache_authority_for_altered_or_missing_proof(monkeypatch, tmp_path, fault):
    f = _sample()
    build, _ = _build(tmp_path, monkeypatch, f)
    process = daily.process
    reached = []

    def altered(*a, **kw):
        original = kw["rebuilt"]
        (day, entry, audit), = original.comparisons
        reached.append(day)
        if fault == "tail":
            changed = replace(original, lineage="0" * 64)
        elif fault == "copied":
            changed = None
        elif fault == "duplicate":
            changed = replace(original, comparisons=original.comparisons * 2)
        else:
            if fault == "entry":
                entry = "0" * 64
            if fault == "reviews":
                audit = "0" * 64
            if fault == "day":
                day = MON
            changed = replace(original, comparisons=((day, entry, audit),))
        return process(*a, **dict(kw, rebuilt=changed))

    monkeypatch.setattr(daily, "process", altered)
    with pytest.raises(ValueError):
        build("blocked")
    assert reached == [DEC] and not (tmp_path / "blocked").exists()
