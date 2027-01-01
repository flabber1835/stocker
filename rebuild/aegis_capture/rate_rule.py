"""Private replay only. Compare a retained rate change without editing either capture."""

from dataclasses import dataclass, replace
from datetime import date
from enum import Enum

from stocker_batch import aegis_amendments, aegis_issuer, aegis_panel, rc1_actions
from stocker_batch.aegis_books import lots, require
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, session_input

# The disposable guest substitutes the screen only after importing this module.
_original_screen = aegis_amendments.screen


class Refusal(Enum):
    CANDIDATE = "11"
    TERMS = "12"
    PAYMENT_DUE = "13"
    FOREIGN = "14"
    RECORD = "15"
    PRECISION = "16"
    COMPANION = "17"
    ISSUER_UNRESOLVED = "21"
    ISSUER_QUARANTINE = "22"
    DIRECTORY = "23"
    ENTITLEMENT = "24"
    COMPLETED = "25"
    PAST_ALIAS = "26"
    PRESENT_ALIAS = "27"
    RIGHT = "28"
    CLAIM = "29"
    OWNERSHIP = "30"
    DISAGREEMENT = "31"
    LISTING = "32"
    POST_ISSUER = "33"
    POST_QUARANTINE = "34"
    ORDINARY_SHAPE = "70"
    COMPETING = "71"
    ORDINARY_PROOF = "72"
    RATE_PROOF = "73"
    JOINT_PANEL = "74"


class Refused(ValueError):
    def __init__(self, step):
        super().__init__("Held comparison refused")
        self.step = step


def _check(test, step):
    if not test:
        raise Refused(step)


def _rule_event(state, observation, previous):
    prior, day = date.fromisoformat(state["session"]), observation.receipt.session
    current = observation.actions
    for capture, when in ((previous, prior), (current, day)):
        require((capture.start, capture.end) == action_window(when, when))
        rc1_actions.check_families(capture.groups)
        rc1_actions._validate(capture.groups, capture.start, capture.end, set(), frozen=True)

    tracked = set(state["prices"])
    for portfolio in state["books"].values():
        tracked.update(lot.security_id for lot in lots(portfolio.book))
    watched = {v["ticker"]: k for k, v in state["assets"].items() if v["sid"] in tracked}
    cash = aegis_amendments.CASH
    earlier = {r["id"]: r for r in previous.groups.get(cash, ())}
    candidates = [r for r in current.groups.get(cash, ())
                  if r["symbol"] in watched and r["ex_date"] <= str(prior)
                  and r["id"] in earlier and r.get("rate") != earlier[r["id"]].get("rate")]
    _check(len(candidates) == 1, Refusal.CANDIDATE)
    new = candidates[0]
    old = earlier[new["id"]]
    symbol, code, ex = new["symbol"], new["cusip"], session_input(new["ex_date"])
    fingerprint = aegis_amendments._fingerprint
    _check(fingerprint(dict(old, rate=new["rate"])) == fingerprint(new), Refusal.TERMS)
    _check(new["payable_date"] > str(day), Refusal.PAYMENT_DUE)
    for capture, row in ((previous, old), (current, new)):
        # The ordinary parser checks positive Decimal, foreign flag, currency,
        # both dates and all payment terms. Check companions by name AND code.
        # Identify two independently necessary preconditions. Keep the full
        # original component parser, including its singleton requirement.
        _check(row.get("foreign") is True, Refusal.FOREIGN)
        _check(row.get("record_date") == str(ex), Refusal.RECORD)
        components = tuple(aegis_amendments._components(capture, symbol, code, ex))
        _check(len(components) == 1 and components[0] is row, Refusal.COMPANION)
        _check(row["rate"].adjusted() <= 7 and row["rate"].as_tuple().exponent >= -18, Refusal.PRECISION)
        for kind, rows in capture.groups.items():
            for peer in rows:
                if peer is row or not rc1_actions.overlaps(kind, peer, {symbol}, {code}):
                    continue
                _check(kind == cash and peer["payable_date"] != row["payable_date"]
                       and peer["symbol"] == symbol and peer["cusip"] == code, Refusal.COMPANION)
    return watched[symbol], ex, old, new


def _rule_identity(state, observation, terms, key, symbol, code):
    eligible = {str(k): v for k, v in observation.eligible.items()}
    aegis_amendments._check_identity(state, eligible, key, code, terms)
    assets, dormant = state["assets"], state.get("identities", {})
    asset = assets[key]
    sid, issuer = asset["sid"], asset["issuer"]
    _check(issuer and not issuer.startswith("UNRESOLVED:"), Refusal.ISSUER_UNRESOLVED)
    _check(issuer not in aegis_issuer.quarantined(assets, dormant), Refusal.ISSUER_QUARANTINE)
    _check(code in (asset.get("cusip"), (terms.get("cusips") or {}).get(key)), Refusal.DIRECTORY)
    _check(symbol not in terms["entitlements"], Refusal.ENTITLEMENT)
    _check(all(value[0] != code for value in (terms.get("completed") or {}).values()), Refusal.COMPLETED)
    figis = set(asset["figi"])
    for group in (assets, dormant):
        _check(all(other["sid"] != sid and figis.isdisjoint(other["figi"])
                   for uid, other in group.items() if uid != key), Refusal.PAST_ALIAS)
    # An excluded listing can still identify the same security. Only the
    # target must be eligible. Other classifications cannot hide an alias.
    _check(all(item.decision is not None
               and figis.isdisjoint((item.decision.composite, item.decision.share_class))
               for uid, item in observation.catalog.entries.items() if str(uid) != key), Refusal.PRESENT_ALIAS)
    _check(all(right["ticker"] != symbol and right["cusip"] != code
               for right in state.get("receivables", {}).values()), Refusal.RIGHT)
    _check(not any(c.security_id == sid for p in state["books"].values() for c in p.book.claims), Refusal.CLAIM)
    return sid, issuer


@dataclass(frozen=True)
class _Rate:
    key: str
    sid: str
    issuer: str
    code: str
    edits: aegis_amendments._Amendments


def _rate_proof(state, observation, previous, terms, unheld):
    key, ex, old, new = _rule_event(state, observation, previous)
    symbol, code = new["symbol"], new["cusip"]
    sid, issuer = _rule_identity(state, observation, terms, key, symbol, code)
    _check(unheld(ex, sid, symbol) is True, Refusal.OWNERSHIP)
    prior, current = map(aegis_amendments._fingerprint, (old, new))
    audit = [dict(rule="unowned-rate", symbol=symbol, ex_date=str(ex), prior=prior, current=current)]
    return _Rate(key, sid, issuer, code, aegis_amendments._Amendments({current: old}, audit))


def _disjoint(state, observation, rate, ordinary):
    _check(len(ordinary.audit) == len(ordinary.originals) == 1, Refusal.ORDINARY_SHAPE)
    entry, = ordinary.audit
    current = entry["current"]
    _check(ordinary.originals.keys() == {current} and current not in rate.edits.originals,
           Refusal.COMPETING)
    old = ordinary.originals[current]
    _check((entry["rule"] == "foreign-special" and old is not None
            and entry["prior"] == aegis_amendments._fingerprint(old))
           or (entry["rule"] == "unowned-window" and old is None), Refusal.ORDINARY_SHAPE)
    rows = [row for row in observation.actions.groups[aegis_amendments.CASH]
            if aegis_amendments._fingerprint(row) == current]
    listings = [(key, asset) for key, asset in state["assets"].items() if asset["ticker"] == entry["symbol"]]
    original, = rate.edits.originals.values()
    _check(len(rows) == len(listings) == 1 and rows[0]["symbol"] == entry["symbol"] != original["symbol"]
           and rows[0]["id"] != original["id"] and rows[0]["cusip"] != rate.code
           and listings[0][0] != rate.key and listings[0][1]["sid"] != rate.sid, Refusal.COMPETING)


def _project(observation, edits):
    return replace(observation, actions=edits.project(observation.actions))


def _actual(state, observation, previous, terms, edits):
    # Only the historical overlap sees the projection on the actual panel.
    return aegis_panel.roll(state, observation, previous, _amendments=edits, **terms)


def _baseline(state, observation, previous, terms, edits):
    return aegis_panel.roll(state, _project(observation, edits), previous, **terms)


def _compare(state, observation, previous, terms, rate, edits):
    actual = _actual(state, observation, previous, terms, edits)
    reference = _baseline(state, observation, previous, terms, edits)
    _check(actual is not reference and actual == reference, Refusal.DISAGREEMENT)
    listing = actual.assets[rate.key]
    _check(listing["sid"] == rate.sid and listing["ticker"] == rate.edits.audit[0]["symbol"]
           and listing["issuer"] == rate.issuer and listing["cusip"] == rate.code, Refusal.LISTING)
    _check(not {"issuer_conflict", "issuer_successor"}.intersection(listing), Refusal.POST_ISSUER)
    _check(rate.issuer not in aegis_issuer.quarantined(actual.assets, actual.identities), Refusal.POST_QUARANTINE)
    return actual, reference


def _ordinary_only(state, observation, previous, terms, unheld, rate, ordinary):
    actual, reference, audit = _original_screen(
        state, _project(observation, rate.edits), previous, terms, unheld=unheld)
    _check(audit == ordinary.audit and actual is not reference and actual == reference, Refusal.ORDINARY_PROOF)
    return actual


def _rate_only(state, observation, previous, terms, unheld, rate, ordinary):
    projected = _project(observation, ordinary)
    try:
        _original_screen(state, projected, previous, terms, unheld=unheld)
    except PlanningRefused as error:
        if error.reason != "TESTUDO_PRIOR_ACTION_CONFLICT":
            raise
    else:
        raise Refused(Refusal.RATE_PROOF)
    repeated = _rate_proof(state, projected, previous, terms, unheld)
    _check(repeated == rate, Refusal.RATE_PROOF)
    actual, _ = _compare(state, projected, previous, terms, repeated, repeated.edits)
    return actual


def rate_screen(state, observation, previous, terms, *, unheld=None):
    """Keep ordinary outcomes. Compare one rate and at most one independent ordinary edit."""
    try:
        return _original_screen(state, observation, previous, terms, unheld=unheld)
    except PlanningRefused as error:
        if (error.reason != "TESTUDO_PRIOR_ACTION_CONFLICT" or terms.get("entitlements") is None
                or terms.get("legacy_model") or terms.get("legacy_schedule") or unheld is None):
            raise

    rate = _rate_proof(state, observation, previous, terms, unheld)
    ordinary = aegis_amendments._propose(state, observation, previous, terms, unheld)
    edits = rate.edits
    if ordinary.audit or ordinary.originals:
        _disjoint(state, observation, rate, ordinary)
        left = _ordinary_only(state, observation, previous, terms, unheld, rate, ordinary)
        right = _rate_only(state, observation, previous, terms, unheld, rate, ordinary)
        edits = aegis_amendments._Amendments(edits.originals | ordinary.originals, edits.audit + ordinary.audit)
        actual, reference = _compare(state, observation, previous, terms, rate, edits)
        _check(actual == left == right, Refusal.JOINT_PANEL)
    else:
        actual, reference = _compare(state, observation, previous, terms, rate, edits)
    return actual, reference, edits.audit
