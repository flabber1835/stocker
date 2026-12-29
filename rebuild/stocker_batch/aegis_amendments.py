"""Bounded comparison of earlier foreign cash notices. Never change the retained capture."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date

from . import aegis_actions, aegis_panel, rc1_actions, rc1_evidence
from .aegis_books import lots, require
from .alpaca_data import action_window
from .planning import PlanningRefused, session_input

CASH = "cash_dividends"


def _fingerprint(row):
    return rc1_actions.fingerprint(CASH, row)


@dataclass(frozen=True)
class _Amendments:
    originals: dict
    audit: list

    def project(self, capture):
        """Apply only exact fingerprints, including after the schedule resolver."""
        rows = []
        for row in capture.groups.get(CASH, ()):
            prior = self.originals.get(_fingerprint(row), row)
            if prior is not None:
                rows.append(prior)
        return replace(capture, groups={**capture.groups, CASH: rows})


def _components(capture, symbol, code, ex):
    for kind, rows in capture.groups.items():
        for row in rows:
            when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
            if when == str(ex) and rc1_actions.overlaps(kind, row, {symbol}, {code}):
                require(kind == CASH and row.get("ex_date") == row.get("record_date") == str(ex)
                        and row.get("foreign") is True and row.get("currency") in (None, "USD"))
                aegis_actions._payment(dict(ticker=symbol, cusip=code), ex, row)
                yield row


def _check_identity(state, eligible, key, code, terms):
    asset = state["assets"][key]
    item = eligible.get(key)
    require(item and item.asset.ticker == asset["ticker"] and item.decision.status == "eligible"
            and all(asset["figi"]) and asset["figi"] == [item.decision.composite, item.decision.share_class]
            and rc1_evidence.valid_cusip(code) and asset.get("cusip") in (None, code)
            and not {"issuer_conflict", "issuer_successor"}.intersection(asset))
    for uid, confirmed in (terms.get("cusips") or {}).items():
        require((uid == key) == (confirmed == code))
    require(asset["ticker"] not in (terms.get("completed") or {})
            and key not in state.get("identities", {})
            and sum(v.asset.ticker == asset["ticker"] for v in eligible.values()) == 1)
    for identity in (state["assets"], state.get("identities", {})):
        for uid, other in identity.items():
            if uid != key:
                require(other["ticker"] != asset["ticker"] and other.get("cusip") != code)
    require(not any(right["sid"] == asset["sid"] for right in state.get("receivables", {}).values()))


def _claim_date(claim):
    # The suffix of a legacy source is opaque. Only claim.security_id binds the listing.
    source = claim.source
    require(claim.kind == "dividend" and source and source.startswith("cash-") and source[15:16] == "-"
            and source[16:])
    return session_input(source[5:15])


def _propose(state, obs, previous, terms, unheld):
    day, prior = obs.receipt.session, date.fromisoformat(state["session"])
    current = obs.actions
    require((previous.start, previous.end) == action_window(prior, prior)
            and (current.start, current.end) == action_window(day, day))
    required = set(state["prices"])
    claims = defaultdict(list)
    for portfolio in state["books"].values():
        required.update(l.security_id for l in lots(portfolio.book))
        for claim in portfolio.book.claims:
            claims[claim.security_id].append(claim)
    watched = {v["ticker"]: k for k, v in state["assets"].items() if v["sid"] in claims}
    eligible = {str(k): v for k, v in obs.eligible.items()}
    counts = [Counter(r.get("id") for rows in cap.groups.values() for r in rows) for cap in (previous, current)]
    earlier = {_fingerprint(row) for row in previous.groups.get(CASH, ())}
    candidates = set()
    for row in current.groups.get(CASH, ()):
        symbol = row.get("symbol")
        if (symbol in watched and row.get("foreign") is True and row.get("ex_date")
                and row["ex_date"] <= str(prior) and _fingerprint(row) not in earlier):
            candidates.add((symbol, row.get("cusip"), session_input(row["ex_date"])))

    originals, audit = {}, []
    for symbol, code, ex in sorted(candidates):
        key = watched[symbol]
        _check_identity(state, eligible, key, code, terms)
        asset = state["assets"][key]
        sid = asset["sid"]
        before, now = (list(_components(c, symbol, code, ex)) for c in (previous, current))
        require(before and now)
        for rows, ids in zip((before, now), counts, strict=True):
            require(all(ids[r["id"]] == 1 and r["payable_date"] > str(day) for r in rows))
        if len(before) == len(now) == 1:
            old, new = before[0], now[0]
            # Foreign singletons take the same adjustment, gross and release
            # path for both flags. A companion could change the grouping.
            require(old["special"] is not new["special"]
                    and _fingerprint(dict(old, special=new["special"])) == _fingerprint(new))
            matched = [c for c in claims[sid] if _claim_date(c) == ex]
            require(matched and all(state["delayed"][c.source] == new["payable_date"] for c in matched))
            originals[_fingerprint(new)] = old
            audit.append(dict(rule="foreign-special", symbol=symbol, prior=_fingerprint(old),
                              current=_fingerprint(new)))
        else:
            # A later processing horizon can expose more components of an
            # older payment. Require positive, independently dated nonownership.
            known = {_fingerprint(r) for r in before}
            require(known < {_fingerprint(r) for r in now} and asset.get("cusip") == code
                    and sid not in required and all(_claim_date(c) < ex for c in claims[sid]))
            additions = [r for r in now if _fingerprint(r) not in known]
            require(all(not counts[0][r["id"]] and str(previous.end) < r["process_date"] <= str(current.end)
                        and r["process_date"] == r["payable_date"] for r in additions))
            require(unheld is not None and unheld(ex, sid, symbol) is True)
            for fp in sorted(map(_fingerprint, additions)):
                originals[fp] = None
                audit.append(dict(rule="unowned-window", symbol=symbol, ex_date=str(ex), current=fp))
    return _Amendments(originals, audit)


def screen(state, observation, previous, terms, *, unheld=None):
    """Run the strict path first. Compare both market panels before accepting a correction."""
    try:
        return aegis_panel.roll(state, observation, previous, **terms), None, []
    except PlanningRefused as error:
        if (error.reason != "TESTUDO_PRIOR_ACTION_CONFLICT" or terms.get("entitlements") is None
                or terms.get("legacy_model") or terms.get("legacy_schedule")):
            raise
        edits = _propose(state, observation, previous, terms, unheld)
        if not edits.audit:
            raise
    actual = aegis_panel.roll(state, observation, previous, _amendments=edits, **terms)
    baseline = replace(observation, actions=edits.project(observation.actions))
    reference = aegis_panel.roll(state, baseline, previous, **terms)
    require(actual == reference)
    return actual, reference, edits.audit
