"""Native daily comparisons. Never use a diagnostic result to select an outcome."""

from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import date
import re

from stocker_batch import aegis_amendments, aegis_journal as log, aegis_max
from stocker_batch.aegis_books import require
from stocker_batch.planning import PlanningRefused, session_input

from . import rate_rule, watch


def counts(controller, day):
    """The independent controller supplies the complete pre- and post-close rosters."""
    previous = controller.native.session
    before = aegis_max.roster(controller.helpers, previous, previous)
    progressed = tuple(replace(h, prior=h.prior + 1) for h in controller.expected(day))
    return 1 + len(before), 1 + len(aegis_max.roster(progressed, day, day))


def audit(day, rows):
    require(type(rows) is list and len(rows) in (1, 2)
            and all(type(row) is dict and row.keys() == {"rule", "symbol", "ex_date", "prior", "current"}
                    for row in rows))
    rules = tuple(r["rule"] for r in rows)
    require(rules in (("unowned-rate",), ("spin-watch",), ("unowned-rate", "spin-watch"))
            and len({r["symbol"] for r in rows}) == len(rows))
    for row in rows:
        when = session_input(row["ex_date"])
        require(type(row["symbol"]) is str and row["symbol"] and row["ex_date"] == str(when)
                and (when > day if row["rule"] == "spin-watch" else when < day)
                and row["prior"] != row["current"]
                and all(type(row[k]) is str and re.fullmatch("[0-9a-f]{64}", row[k]) and row[k] != "0" * 64
                        for k in ("prior", "current")))


def _rate_receipt(row, previous, current):
    """Match both fingerprints to the same event, independently of the comparison output."""
    old, new = ([event for event in capture.groups.get(aegis_amendments.CASH, ())
                 if event.get("symbol") == row["symbol"] and event.get("ex_date") == row["ex_date"]]
                for capture in (previous, current))
    require(len(old) == len(new) == 1 and old[0]["id"] == new[0]["id"]
            and aegis_amendments._fingerprint(old[0]) == row["prior"]
            and aegis_amendments._fingerprint(new[0]) == row["current"])


def compare(state, observation, previous, terms, unheld, refusal, controller):
    """An ordinary refusal is necessary, but never sufficient, for a correction."""
    if (aegis_amendments.screen is not rate_rule._original_screen
            or not callable(unheld) or terms.get("entitlements") is None
            or terms.get("legacy_schedule") or terms.get("legacy_model")):
        raise refusal
    if refusal.reason == "TESTUDO_PRIOR_ACTION_CONFLICT":
        try:
            actual, reference, rows = rate_rule.rate_screen(state, observation, previous, terms, unheld=unheld)
        except PlanningRefused as error:
            if error.reason != "TESTUDO_ANNOUNCEMENT_CONFLICT":
                raise
        else:
            if len(rows) != 1 or rows[0]["rule"] != "unowned-rate":
                raise refusal
            require(actual is not None and actual is not reference and actual == reference)
            audit(observation.receipt.session, rows)
            _rate_receipt(rows[0], previous, observation.actions)
            return actual, reference, rows, None
    elif refusal.reason != "TESTUDO_ANNOUNCEMENT_CONFLICT":
        raise refusal
    if not any(r.get("new_symbol") == r.get("source_symbol") and r.get("new_cusip") == r.get("source_cusip")
               for r in previous.groups.get("spin_offs", ())):
        raise refusal
    day = observation.receipt.session
    # A collector preflight can only screen a panel. The journal always
    # supplies a controller and independently checks both complete rosters.
    roster = counts(controller, day) if controller is not None else (len(state["books"]),) * 2
    actual, reference, rows, proof = watch.compare(
        state, observation, previous, terms, unheld=unheld, counts=roster)
    audit(day, rows)
    if rows[0]["rule"] == "unowned-rate":
        _rate_receipt(rows[0], previous, observation.actions)
    require(type(proof) is watch.Comparison and proof.day == day and actual is not reference and actual == reference
            and rows[-1]["rule"] == "spin-watch" and rows[-1]["symbol"] == proof.symbols[0])
    return actual, reference, rows, proof


def original(tip, controller, context, reference, raw, close, proof, expected):
    """Compute the third result with the original warnings and unsupported flags intact."""
    require(reference.announcements == proof.watches and proof.original.announcements != proof.watches)
    control = deepcopy(controller)
    state, other = log.books.advance(tip.state, control, proof.original, context)
    require(state["announcements"] == proof.original.announcements
            and log.serialize(dict(state, announcements=proof.watches)) == raw
            and other.model_dump_json() == close.model_dump_json())
    reading = control.advance(other)
    log.books.validate(state, control)
    require((log.decision(reading), log._ballot(control, reading)) == expected)


@dataclass(frozen=True)
class Pending:
    """Small, rebuild-only identity evidence for a single unresolved warning."""

    symbols: tuple
    codes: frozenset
    selected: dict
    term: dict

    @classmethod
    def from_proof(cls, proof, row):
        parent = proof.selected[proof.symbols[0]]
        term, = proof.watches[parent.key]
        prior, = proof.original.announcements[parent.key]
        require((term["due"], term["fingerprint"], prior["fingerprint"]) ==
                (row["ex_date"], row["current"], row["prior"]))
        return cls(proof.symbols, proof.codes, proof.selected, dict(term))

    def _state(self, state, due, count):
        require(watch._listings(state["assets"], state.get("identities", {}), self.symbols, self.codes)
                == self.selected)
        watch._absent(state, self.selected, self.codes, prior=set(), count=count)
        for name, item in self.selected.items():
            terms = state["announcements"].get(item.key, [])
            require(terms == ([self.term] if not due and name in self.symbols else []))
            if due and name in self.symbols:
                asset = state["assets"][item.key]
                require(asset["closes"][:-1] == [None] * 253 and asset["dollars"][:-1] == [0.] * 19)

    def check(self, prior, state, observation, previous, terms, cross, controller):
        day = observation.receipt.session
        earlier, due = date.fromisoformat(prior["session"]), session_input(self.term["due"])
        require(earlier < day <= due and state["session"] == str(day) and terms.get("entitlements") is not None
                and not terms.get("legacy_schedule") and not terms.get("legacy_model"))
        before, after = counts(controller, day)
        self._state(prior, False, before)
        watch._directory(observation, self.selected, self.symbols)
        watch._separate(previous, observation.actions, terms, self.selected, self.codes, self.term["event"])
        for capture, when in ((previous, earlier), (observation.actions, day)):
            row, = [v for v in watch._index(capture, when).values() if v["id"] == self.term["event"]]
            require(watch._watch(row) == self.term)
        require(all(a.sid not in cross.events for a in self.selected.values()))
        self._state(state, day == due, after)
        return None if day == due else self
