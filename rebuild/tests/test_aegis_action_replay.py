"""The journal compares both paths before publishing any corrected close."""

from dataclasses import replace
import json

import pytest

from stocker_batch import aegis_journal as journal, aegis_max
from test_aegis_daily import DAY, actions, controller, decode, first, launch, restart


def _pair(monkeypatch):
    screen = journal.aegis_amendments.screen
    review = dict(rule="foreign-special", symbol="T0", prior="a" * 64, current="b" * 64)

    def pair(*args, **kw):
        actual, reference, evidence = screen(*args, **kw)
        assert reference is None and not evidence
        return actual, replace(actual), [review]

    monkeypatch.setattr(journal.aegis_amendments, "screen", pair)
    return review


def test_amendment_is_bound_into_the_new_entry_and_replays(tmp_path, launch, monkeypatch):
    review = _pair(monkeypatch)
    tip = first(tmp_path, launch)
    entry = journal.read(tmp_path / "history" / f"{DAY}.json")
    assert json.loads(entry)["action_reviews"] == [review]
    assert restart(tmp_path, launch[0]).lineage == tip.lineage == journal.digest(entry)
    c, r = controller()
    original = journal.Verified(journal.unpack(launch[0]), r, "a" * 64)
    rebuilt, raw, checkpoint = journal.transition(original, c, launch[1], actions(aegis_max.START), b"market", decode)
    assert rebuilt.lineage == tip.lineage and raw == entry and checkpoint == journal.serialize(tip.state)


@pytest.mark.parametrize("fault", ["checkpoint", "marks", "decision", "published", "votes"])
def test_difference_blocks_before_publishing(tmp_path, launch, monkeypatch, fault):
    _pair(monkeypatch)
    advance = journal.books.advance
    count = 0

    def change(*args):
        nonlocal count
        state, close = advance(*args)
        count += 1
        if count == 2:
            if fault == "checkpoint":
                state["delayed"]["unexpected"] = "2027-01-01"
            elif fault == "marks":
                close = close.model_copy(update={"l20": .02})
        return state, close

    monkeypatch.setattr(journal.books, "advance", change)
    if fault in ("decision", "published"):
        update = aegis_max.Controller.advance
        original = []

        def changed_decision(self, close):
            reading = update(self, close)
            if close.session == aegis_max.START:
                original.append(self)
            if close.session == DAY and (self is original[0]) == (fault == "published"):
                return replace(reading, target=reading.target + .01)
            return reading

        monkeypatch.setattr(aegis_max.Controller, "advance", changed_decision)
    if fault == "votes":
        ballots = iter([{}, {"unexpected": True}, {}])
        monkeypatch.setattr(journal, "_ballot", lambda *_: next(ballots))
    with pytest.raises(ValueError, match="Inconsistent Aegis Max"):
        first(tmp_path, launch)
    assert count == 2 and not (tmp_path / "latest.gz").exists()
    for folder in ("context", "history"):
        assert not list((tmp_path / folder).iterdir())


def test_rename_audit_is_limited_to_fresh_warmups():
    from types import SimpleNamespace

    old = dict(ticker="BEFORE", sid="old")
    current = dict(ticker="AFTER", sid="key")
    cross = SimpleNamespace(assets={"key": current})
    state = dict(assets={"key": old})
    assert list(journal._renames(state, cross)) == [
        dict(rule="rename-warmup", listing="key", prior="BEFORE", current="AFTER")]
    old["cusip"] = "037833100"
    assert not list(journal._renames(state, cross))
    del old["cusip"]
    current["ticker"] = old["ticker"]
    assert not list(journal._renames(state, cross))
