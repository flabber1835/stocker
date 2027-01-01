"""Compare an unowned, strictly future spin notice. No authority to deliver or map securities."""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from stocker_batch import aegis_issuer, rc1_actions, rc1_evidence, testudo_collection
from stocker_batch.aegis_books import lots, require
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar, session_input

from . import rate_rule

_KIND = "spin_offs"
_FIELDS = {"id", "source_symbol", "new_symbol", "source_cusip", "new_cusip", "source_rate", "new_rate",
           "record_date", "payable_date", "ex_date", "process_date", "effective_date"}


def _fingerprint(row):
    return rc1_actions.fingerprint(_KIND, row)


def _index(capture, session):
    require((capture.start, capture.end) == action_window(session, session))
    rc1_actions.check_families(capture.groups)
    rc1_actions._validate(capture.groups, capture.start, capture.end, set(), frozen=True)
    return {UUID(row["id"]): row for row in capture.groups.get(_KIND, ())}


def _revision(previous, current, prior, day):
    before, after = _index(previous, prior), _index(current, day)
    # Refuse ambiguity. Never infer a replacement from symbol similarity.
    (event,) = [k for k in before.keys() & after if _fingerprint(before[k]) != _fingerprint(after[k])]
    old, new = before[event], after[event]
    require(prior < day and old.keys() == new.keys() and old.keys() <= _FIELDS
            and old["id"] == new["id"] == str(event)
            and old["new_symbol"] == old["source_symbol"] != new["new_symbol"]
            and old["new_cusip"] == old["source_cusip"] != new["new_cusip"]
            and _fingerprint(dict(old, new_symbol=new["new_symbol"], new_cusip=new["new_cusip"])) ==
            _fingerprint(new))
    for party in ("source", "new"):
        symbol = new[party + "_symbol"]
        amount = new[party + "_rate"]
        require(isinstance(symbol, str) and symbol.isascii() and symbol.isupper() and symbol == symbol.strip()
                and rc1_evidence.valid_cusip(new[party + "_cusip"])
                and type(amount) is Decimal and amount.is_finite() and amount > 0)
    due = session_input(new["ex_date"])
    require(session_input(new["record_date"]) <= prior < day < due and closing_calendar(due).is_session(due)
            and str(due) == new["ex_date"]
            and new["process_date"] == new["payable_date"] == str(due)
            and new.get("effective_date") in (None, str(due)))
    return old, new


def _watch(row):
    return testudo_collection._announcement(_KIND, row, row["ex_date"]).model_dump(mode="json")


def _project(capture, original, replacement):
    rows = capture.groups[_KIND]
    require(sum(r is original for r in rows) == 1)
    return replace(capture, groups={**capture.groups, _KIND:
                                    [replacement if r is original else r for r in rows]})


@dataclass(frozen=True)
class Listing:
    key: str
    name: str
    sid: str
    issuer: str
    figi: tuple


def _possible(name, symbols):
    return name.startswith(symbols) or any(
        len(s) > len(suffix) and s.endswith(suffix) and name == s[:-len(suffix)]
        for s in symbols for suffix in ("V", "VV"))


def _listings(assets, dormant, symbols, codes):
    # Include issuer peers and ticker extensions as extra vetoes only. A
    # similar spelling can never bind a security, CUSIP or entitlement.
    issuers = {a["issuer"] for a in assets.values() if _possible(a["ticker"], symbols)}
    blocked = aegis_issuer.quarantined(assets, dormant)
    selected = {}
    figis, ids = set(), set()
    for key, item in assets.items():
        name, issuer = item["ticker"], item["issuer"]
        if issuer not in issuers:
            continue
        pair, sid = tuple(item["figi"]), item["sid"]
        require(name not in selected and key not in dormant and sid and issuer and issuer not in blocked
                and not {"issuer_conflict", "issuer_successor"}.intersection(item)
                and len(pair) == len(set(pair)) == 2 and all(pair) and figis.isdisjoint(pair)
                and ids.isdisjoint({sid, key}) and item.get("cusip") is None)
        selected[name] = Listing(key, name, sid, issuer, pair)
        figis.update(pair)
        ids.update((key, sid))
    require(set(symbols) <= selected.keys() and not selected[symbols[0]].issuer.startswith("UNRESOLVED:"))
    for group in (assets, dormant):
        for key, item in group.items():
            if group is assets and item["ticker"] in selected:
                continue
            require(not _possible(item["ticker"], symbols) and item["issuer"] not in issuers
                    and item.get("cusip") not in codes and ids.isdisjoint({key, item["sid"]})
                    and figis.isdisjoint(item["figi"]))
    return selected


def _directory(obs, selected, symbols):
    eligible = {str(k): item for k, item in obs.eligible.items()}
    figis = {f for item in selected.values() for f in item.figi}
    seen = set()
    for key, item in obs.catalog.entries.items():
        require(item.decision is not None)
        name = item.asset.ticker
        pair = item.decision.composite, item.decision.share_class
        if name in selected:
            listing = selected[name]
            require(name not in seen and str(key) == listing.key == str(item.asset.asset_id)
                    and item.decision.status == "eligible" and eligible[listing.key] == item
                    and pair == listing.figi)
            seen.add(name)
        else:
            require(not _possible(name, symbols) and figis.isdisjoint(pair))
    require(seen == selected.keys())


def _separate(previous, current, terms, selected, codes, event):
    names = set(selected)
    keys = {a.key for a in selected.values()}
    for group in ("completed", "entitlements"):
        require(all(name not in names and value[0] not in codes
                    for name, value in (terms.get(group) or {}).items()))
    require(all(k not in keys and code not in codes for k, code in (terms.get("cusips") or {}).items()))
    require(names.isdisjoint(terms.get("adjustments") or {}))
    for capture in (previous, current):
        for kind, rows in capture.groups.items():
            for row in rows:
                if row["id"] == event:
                    continue
                require(not rc1_actions.overlaps(kind, row, names, codes))
                isin = row.get("isin")
                if isin and isin.startswith("US"):
                    require(len(isin) == 12 and isin[2:11] not in codes)


def _absent(state, selected, codes, *, prior, count=63):
    ids = {value for item in selected.values() for value in (item.sid, item.key)}
    require(type(count) is int and len(state["books"]) == count >= 61 and ids.intersection(state["prices"]) == prior)
    for portfolio in state["books"].values():
        b = portfolio.book
        require(not b.pending and (not b.preference or b.preference.security_id not in ids)
                and all(v.security_id not in ids for v in (*lots(b), *b.claims, *b.cooling)))
    for r in state.get("receivables", {}).values():
        require(r["sid"] not in ids and r["ticker"] not in selected and r["cusip"] not in codes)


@dataclass(frozen=True)
class Comparison:
    day: date
    symbols: tuple
    codes: frozenset
    selected: dict
    original: object
    watches: dict
    count: int = 63

    def check_tip(self, state):
        require(state["session"] == str(self.day) and state["announcements"] == self.watches
                and _listings(state["assets"], state.get("identities", {}), self.symbols, self.codes) == self.selected)
        _absent(state, self.selected, self.codes, prior=set(), count=self.count)


def _check_prior(watches, selected, parent, old, new):
    keys = {item.key for item in selected.values()}
    matches = [(k, entries) for k, entries in watches.items() if k in keys or any(
        UUID(t["event"]) == UUID(old["event"]) or t["fingerprint"] in {old["fingerprint"], new["fingerprint"]}
        for t in entries)]
    require(matches == [(parent, [old])])


def _screen(state, obs, previous, terms, unheld):
    current, ref, audit = rate_rule.rate_screen(state, obs, previous, terms, unheld=unheld)
    require((ref is None and not audit) or
            (ref is not current and ref == current and len(audit) == 1 and audit[0]["rule"] == "unowned-rate"))
    return current, audit


def compare(state, observation, previous, terms, *, unheld, counts=(63, 63)):
    """Retain a revision as a risk warning only, after the normal screen refuses it."""
    require(terms.get("entitlements") is not None and not terms.get("legacy_schedule")
            and not terms.get("legacy_model") and callable(unheld))
    try:
        rate_rule.rate_screen(state, observation, previous, terms, unheld=unheld)
    except PlanningRefused as error:
        if error.reason != "TESTUDO_ANNOUNCEMENT_CONFLICT":
            raise
    else:
        raise ValueError("Expected a changed announcement")

    prior, day = date.fromisoformat(state["session"]), observation.receipt.session
    old, new = _revision(previous, observation.actions, prior, day)
    symbols = new["source_symbol"], new["new_symbol"]
    codes = frozenset((new["source_cusip"], new["new_cusip"]))
    selected = _listings(state["assets"], state.get("identities", {}), symbols, codes)
    _directory(observation, selected, symbols)
    _separate(previous, observation.actions, terms, selected, codes, new["id"])
    parent, child = (selected[name] for name in symbols)
    before, after = counts
    _absent(state, selected, codes, prior={parent.sid}, count=before)
    require(unheld(session_input(new["record_date"]), parent.sid, parent.name) is True)

    earlier, revised = _watch(old), _watch(new)
    _check_prior(state["announcements"], selected, parent.key, earlier, revised)
    updated = dict(state, announcements={**state["announcements"], parent.key: [revised]})
    actual, audit = _screen(updated, observation, _project(previous, old, new), terms, unheld)
    frozen = replace(observation, actions=_project(observation.actions, new, old))
    baseline, original = _screen(state, frozen, previous, terms, unheld)
    require(audit == original and actual is not baseline and
            _listings(actual.assets, actual.identities, symbols, codes) == selected
            and not any(a.sid in actual.events for a in selected.values()))
    _check_prior(baseline.announcements, selected, parent.key, earlier, revised)
    warning = [(revised["due"], False)]
    require(child.key not in baseline.unsupported and baseline.unsupported.get(parent.key) == warning)
    watches = dict(sorted({**baseline.announcements, parent.key: [revised], child.key: [revised]}.items()))
    reference = replace(baseline, announcements=watches, unsupported={**baseline.unsupported, child.key: warning})
    require(actual == reference and list(actual.announcements) == list(watches)
            and _watch(old) == earlier and _watch(new) == revised)
    _check_prior(state["announcements"], selected, parent.key, earlier, revised)
    record = dict(rule="spin-watch", symbol=parent.name, ex_date=revised["due"],
                  prior=earlier["fingerprint"], current=revised["fingerprint"])
    return actual, reference, [*audit, record], Comparison(day, symbols, codes, selected, baseline, watches, after)
