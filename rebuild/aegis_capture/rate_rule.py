"""Private replay only. Compare a retained rate change without editing either capture."""

from dataclasses import replace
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


def rate_screen(state, observation, previous, terms, *, unheld=None):
    """Retain every existing outcome except the single proved native overlap conflict."""
    try:
        return _original_screen(state, observation, previous, terms, unheld=unheld)
    except PlanningRefused as error:
        if (error.reason != "TESTUDO_PRIOR_ACTION_CONFLICT" or terms.get("entitlements") is None
                or terms.get("legacy_model") or terms.get("legacy_schedule") or unheld is None):
            raise

    key, ex, old, new = _rule_event(state, observation, previous)
    symbol, code = new["symbol"], new["cusip"]
    sid, issuer = _rule_identity(state, observation, terms, key, symbol, code)
    _check(unheld(ex, sid, symbol) is True, Refusal.OWNERSHIP)
    prior, current = map(aegis_amendments._fingerprint, (old, new))
    audit = [dict(rule="unowned-rate", symbol=symbol, ex_date=str(ex), prior=prior, current=current)]
    edits = aegis_amendments._Amendments({current: old}, audit)
    actual = aegis_panel.roll(state, observation, previous, _amendments=edits, **terms)
    baseline = replace(observation, actions=edits.project(observation.actions))
    reference = aegis_panel.roll(state, baseline, previous, **terms)
    listing = actual.assets[key]
    _check(actual == reference, Refusal.DISAGREEMENT)
    _check(listing["sid"] == sid and listing["ticker"] == symbol
           and listing["issuer"] == issuer and listing["cusip"] == code, Refusal.LISTING)
    _check(not {"issuer_conflict", "issuer_successor"}.intersection(listing), Refusal.POST_ISSUER)
    _check(issuer not in aegis_issuer.quarantined(actual.assets, actual.identities), Refusal.POST_QUARANTINE)
    return actual, reference, audit
