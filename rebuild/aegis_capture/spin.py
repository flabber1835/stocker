"""The dated FLEX comparison. Diagnostic and reviewed readers have separate entry points."""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
import re
from uuid import UUID

from stocker_batch import aegis_actions, aegis_issuer, rc1_actions, rc1_evidence
from stocker_batch.aegis_books import lots, require
from stocker_batch.planning import PlanningRefused, session_input

from . import rate_rule


_REPORT = b"R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other"
HELD = "R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000"
_KIND = "spin_offs"
_DUE = "2027-01-04"
_RECORD = "2026-12-21"
_PARENT, _CHILD = "Y2573F102", "05460J100"
_NAMES = {"FLEX", "AXMVV", "AXM"}
_CODES = {_PARENT, _CHILD}
_FIELDS = ("source_symbol", "source_cusip", "new_symbol", "new_cusip", "source_rate", "new_rate",
           "record_date", "payable_date", "ex_date", "process_date", "effective_date")


def _code(row, name):
    if name not in row:
        return "M"
    value = row[name]
    if value is None:
        return "N"
    if value == "":
        return "E"
    if name.endswith("_symbol"):
        return {"FLEX": "F", "FLEXV": "V", "AXMVV": "W", "AXM": "A"}.get(value, "O")
    if name.endswith("_cusip"):
        return "Y" if value == (_PARENT if name == "source_cusip" else _CHILD) else "O"
    if name.endswith("_rate"):
        return "1" if type(value) in (int, Decimal) and value == 1 else "O"
    if name == "process_date":
        try:
            return "D" if str(session_input(value)) == value else "O"
        except ValueError:
            return "O"
    return "D" if value == (_RECORD if name == "record_date" else _DUE) else "O"


def _fingerprint(row):
    return rc1_actions.fingerprint(_KIND, row)


def _mask(old, new):
    changed = old.keys() ^ new.keys()
    for name in old.keys() & new.keys():
        if _fingerprint({name: old[name]}) != _fingerprint({name: new[name]}):
            changed.add(name)
    return "".join("1" if name in changed else "0" for name in _FIELDS) + (
        "1" if changed.difference(_FIELDS) else "0")


def _rows(capture, event):
    rc1_actions.check_families(capture.groups)
    (kind, row), = ((kind, row) for kind, rows in capture.groups.items() for row in rows
                    if UUID(row["id"].strip()) == event)
    require(kind == _KIND)
    return row


@dataclass(frozen=True)
class Review:
    old: str
    new: str
    changes: str
    proof: "Proof | None"

    def _validate(self, status):
        for code in self.old, self.new:
            require(re.fullmatch(r"(?:[MNEOFVWA][MNEOY]){2}[MNEO1]{2}[MNEOD]{5}", code))
        require(re.fullmatch("[01]{12}", self.changes) and "1" in self.changes
                and re.fullmatch("HELD|MATCH|STEP2[0-9]", status))
        if status != "HELD":
            require(re.fullmatch("F[YEMN][WAEMN][YEMN]11DDDD[MND]", self.old)
                    and (self.old[2] in "AW" or self.old[3] == "Y")
                    and re.fullmatch("FYAY11DDDD[MND]", self.new)
                    and self.old[4:] == self.new[4:]
                    and self.changes == "".join("1" if a != b else "0"
                                                for a, b in zip(self.old, self.new, strict=True)) + "0")

    @staticmethod
    def check_match(text):
        """Validate the expected wire shape only. Never derive a proof from it."""
        require(type(text) is str and 0 < len(text) <= 128 and text.isascii())
        tag, status, old, new, changes = text.split("|")
        require((tag, status) == ("R554", "MATCH"))
        Review(old, new, changes, None)._validate(status)

    def status(self, status):
        require((self.proof is None) == (status == "HELD"))
        self._validate(status)
        result = f"R554|{status}|{self.old}|{self.new}|{self.changes}".encode("ascii")
        require(len(result) <= 128)
        return result


@dataclass(frozen=True)
class Proof:
    names = _NAMES

    event: UUID
    key: str
    sid: str
    issuer: str
    figi: tuple
    prior: str
    current: str
    processed: str

    def _absent(self, state):
        require(len(state["books"]) == 63)
        for p in state["books"].values():
            require(all(item.security_id != self.sid for item in (*lots(p.book), *p.book.claims)))
        for right in state.get("receivables", {}).values():
            require(right["sid"] != self.sid and right["ticker"] not in self.names
                    and right["cusip"] not in _CODES)

    def _identity(self, assets, dormant):
        asset = assets[self.key]
        require(self.key not in dormant and asset["sid"] == self.sid and asset["ticker"] == "FLEX"
                and tuple(asset["figi"]) == self.figi and asset["issuer"] == self.issuer
                and self.issuer not in aegis_issuer.quarantined(assets, dormant)
                and not {"issuer_conflict", "issuer_successor"}.intersection(asset))
        for group in assets, dormant:
            for key, row in group.items():
                if key != self.key:
                    require(row["ticker"] not in self.names and row.get("cusip") not in _CODES
                            and row["sid"] != self.sid and set(self.figi).isdisjoint(row["figi"]))

    def _check_watch(self, watches, digest):
        found = [(k, term) for k, entries in watches.items() for term in entries
                 if UUID(term["event"]) == self.event or term["fingerprint"] in (self.prior, self.current)]
        require(found == [(self.key, dict(event=str(self.event), due=_DUE, processed=self.processed,
                                          fingerprint=digest))])

    def check_tip(self, state):
        self._identity(state["assets"], state.get("identities", {}))
        require(state["assets"][self.key].get("cusip") == _PARENT)
        self._absent(state)
        self._check_watch(state["announcements"], self.current)

    def _substitute(self, watches):
        self._check_watch(watches, self.prior)
        updated = [dict(term, fingerprint=self.current) if term["fingerprint"] == self.prior else term
                   for term in watches[self.key]]
        return {**watches, self.key: sorted(updated, key=lambda term: term["fingerprint"])}

    def _refusal(self, error, comparison):
        require(inspect(error, comparison).proof == self)

    def compare(self, comparison, state, observation, previous, terms, unheld, witnessed):
        """Prove the original refusal again in each fresh build, including detached restore."""
        require(not witnessed)
        try:
            comparison(state, observation, previous, terms, unheld, [])
        except PlanningRefused as error:
            self._refusal(error, comparison)
        else:
            raise ValueError("Missing announcement refusal")

        def screen(snapshot, record, prior):
            return comparison(snapshot, record, prior, terms, unheld, [])

        actual, reference, audit = self.panels(screen, state, observation, previous)
        witnessed.extend(dict(item) for item in audit)
        return actual, reference, audit

    def panels(self, screen, state, observation, previous):
        old, new = (_rows(cap, self.event) for cap in (previous, observation.actions))
        require((_fingerprint(old), _fingerprint(new)) == (self.prior, self.current))

        def project(capture, original, replacement):
            rows = [replacement if row is original else row for row in capture.groups[_KIND]]
            return replace(capture, groups={**capture.groups, _KIND: rows})

        # Actual: keep the native new record. Counterfactual: keep the original
        # preceding row and watches and ask what would happen without the revision.
        updated = dict(state, announcements=self._substitute(state["announcements"]))
        actual, _, audit = screen(updated, observation, project(previous, old, new))
        frozen = replace(observation, actions=project(observation.actions, new, old))
        baseline, _, original = screen(state, frozen, previous)
        require(len(audit) == 1 and audit == original and actual is not baseline)
        self._identity(actual.assets, actual.identities)
        require(actual.assets[self.key].get("cusip") == _PARENT and self.sid not in actual.events)
        self._check_watch(actual.announcements, self.current)
        reference = replace(baseline, announcements=self._substitute(baseline.announcements))
        require(actual == reference and
                tuple(_fingerprint(_rows(cap, self.event)) for cap in (previous, observation.actions)) ==
                (self.prior, self.current))
        self._check_watch(state["announcements"], self.prior)
        audit.append(dict(rule="spin-identity", symbol="FLEX", ex_date=_DUE,
                          prior=self.prior, current=self.current))
        return actual, reference, audit


@dataclass(frozen=True)
class Duplicate(Proof):
    """Private comparison only. This cannot produce a 5.54 MATCH."""
    names = _NAMES | {"FLEXV"}

    def _refusal(self, error, comparison):
        require(duplicate(error, comparison) == self)

    def _absent(self, state):
        super()._absent(state)
        require(all(not p.book.pending for p in state["books"].values()))


def _terms(event, old, new, changes):
    require(old.keys() <= {*_FIELDS, "id"} and new.keys() <= {*_FIELDS, "id"}
            and old["id"] == new["id"] == str(event) and new["source_symbol"] == "FLEX"
            and new["source_cusip"] == _PARENT and new["new_cusip"] == _CHILD
            and new["record_date"] == _RECORD and new["payable_date"] == new["ex_date"] == _DUE
            and new.get("effective_date") in (None, _DUE)
            and all(type(new[k]) is Decimal and new[k] == 1 for k in ("new_rate", "source_rate"))
            and changes[0] == "0" and changes[4:] == "00000000" and "1" in changes[1:4])


def _prove(state, observation, previous, terms, event, old, new, changes):
    _terms(event, old, new, changes)
    # Each identification needs another known link. Never replace a different code.
    require(new["new_symbol"] == "AXM" and old.get("source_cusip") in (_PARENT, None, "")
            and old.get("new_symbol") in ("AXMVV", "AXM", None, "")
            and old.get("new_cusip") in (_CHILD, None, "")
            and (old.get("new_symbol") or old.get("new_cusip")))
    return _protected(Proof, state, observation, previous, terms, event, old, new)


class DuplicateRefused(ValueError):
    def __init__(self, stage):
        super().__init__("Duplicate evidence refused")
        self.stage = stage


def _protected(kind_of_proof, state, observation, previous, terms, event, old, new):
    names = kind_of_proof.names
    stage = 37
    try:
        key, = (key for key, asset in state["assets"].items() if asset["ticker"] == "FLEX")
        source = state["assets"][key]
        sid, issuer = rate_rule._rule_identity(state, observation, terms, key, "FLEX", _PARENT)
        require(sid in state["prices"] and (old.get("source_cusip") == _PARENT or source.get("cusip") == _PARENT)
                and aegis_actions.parent(dict(source, cusip=_PARENT), date.fromisoformat(_DUE), new) == 1)
        stage = 34
        for uid, item in observation.catalog.entries.items():
            if str(uid) != key:
                require(item.asset.ticker not in names or
                        (item.asset.ticker in ("AXMVV", "AXM") and item.decision.status == "excluded"))
        stage = 35
        require(_CHILD not in (terms.get("cusips") or {}).values())
        for group in ("completed", "entitlements"):
            require(all(k not in names and item[0] not in _CODES for k, item in (terms.get(group) or {}).items()))
        stage = 36
        for cap in previous, observation.actions:
            for kind, rows in cap.groups.items():
                for row in rows:
                    if row["id"] != str(event):
                        require(not rc1_actions.overlaps(kind, row, names, _CODES))
        proof = kind_of_proof(event, key, sid, issuer, tuple(source["figi"]), _fingerprint(old),
                              _fingerprint(new), new["process_date"])
        stage = 38
        proof._absent(state)
        stage = 37
        proof._identity(state["assets"], state.get("identities", {}))
        stage = 39
        proof._check_watch(state["announcements"], proof.prior)
        return proof
    except ValueError as error:
        if kind_of_proof is Duplicate and type(error) is ValueError:
            raise DuplicateRefused(stage) from None
        raise


def _cash_pair(previous, current):
    family = "cash_dividends"
    pair = []
    for capture, amount in ((previous, Decimal(1)), (current, Decimal("0.832"))):
        row, = (r for r in capture.groups[family]
                if r.get("symbol") == "ESLT" and r.get("ex_date") == "2026-12-21")
        require(type(row["rate"]) is Decimal and row["rate"] == amount
                and row.get("currency") is None and row["payable_date"] == _DUE)
        pair.append((row["id"], rc1_actions.fingerprint(family, row)))
    (a, old), (b, new) = pair
    require(a and a == b and old != new)
    return dict(rule="unowned-rate", symbol="ESLT", ex_date="2026-12-21", prior=old, current=new)


def reconstruct(state, observation, previous, terms, *, unheld, match):
    """Cold path. Recover the proof from native records and the exact carried notice."""
    require(state["session"] == "2026-12-30" and observation.receipt.session == date(2026, 12, 31)
            and unheld is not None)
    try:
        rate_rule.rate_screen(state, observation, previous, terms, unheld=unheld)
    except PlanningRefused as error:
        require(type(error) is PlanningRefused and error.reason == "TESTUDO_ANNOUNCEMENT_CONFLICT")
    else:
        raise ValueError("Missing announcement refusal")

    current = observation.actions
    cash = _cash_pair(previous, current)
    event, = (UUID(row["id"]) for row in current.groups[_KIND] if row.get("source_symbol") == "FLEX")
    old, new = (_rows(cap, event) for cap in (previous, current))
    changes = _mask(old, new)
    proof = _prove(state, observation, previous, terms, event, old, new, changes)
    codes = ["".join(_code(row, field) for field in _FIELDS) for row in (old, new)]
    require(Review(*codes, changes, proof).status("MATCH").decode("ascii") == match)

    def screen(snapshot, record, prior):
        actual, reference, audit = rate_rule.rate_screen(snapshot, record, prior, terms, unheld=unheld)
        require(actual is not None and actual is not reference and actual == reference and audit == [cash])
        return actual, reference, audit

    actual, reference, audit = proof.panels(screen, state, observation, previous)
    require(audit[0] == cash == _cash_pair(previous, current))
    return actual, reference, audit, proof


def _trace(error, comparison):
    """Only describe the single conflict as witnessed by the original 5.53 path."""
    from . import notices

    require(notices.report(error, comparison) == _REPORT)
    _, check = notices._scope(error, comparison)
    (item, current, active), = notices._conflicts(check)
    require(active and current is not None and current.event == item.event)
    trace = error.__traceback__
    while trace.tb_frame.f_code is not comparison.__code__:
        trace = trace.tb_next
    scope = trace.tb_frame.f_locals
    observation, previous = scope["observation"], scope["previous"]
    old, new = (_rows(cap, item.event) for cap in (previous, observation.actions))
    require(notices._matches((_KIND, old), item) and notices._matches((_KIND, new), current))
    return scope, item.event, old, new


def _review(scope, event, old, new):
    changes = _mask(old, new)
    codes = ["".join(_code(row, field) for field in _FIELDS) for row in (old, new)]
    try:
        proof = _prove(scope["state"], scope["observation"], scope["previous"], scope["terms"],
                       event, old, new, changes)
    except (ValueError, KeyError, TypeError, ArithmeticError):
        proof = None
    return Review(*codes, changes, proof)


def inspect(error, comparison):
    return _review(*_trace(error, comparison))


def duplicate(error, comparison):
    """Reproduce the refusal and inspect the actual old identifier, never its 'O' code alone."""
    scope, event, old, new = _trace(error, comparison)
    review = _review(scope, event, old, new)
    require(review.status("HELD") == HELD.encode("ascii"))
    _terms(event, old, new, review.changes)
    require(review.changes == "001100000000" and new["new_symbol"] == "AXMVV"
            and old["source_symbol"] == old["new_symbol"] == "FLEX"
            and old["source_cusip"] == _PARENT and rc1_evidence.valid_cusip(old["new_cusip"]))
    if old["new_cusip"] != old["source_cusip"]:
        return b"R564|OTHER"
    return _protected(Duplicate, scope["state"], scope["observation"], scope["previous"],
                      scope["terms"], event, old, new)
