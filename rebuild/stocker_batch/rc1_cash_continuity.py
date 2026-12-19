"""Verify one continuing cash buyer's price eligibility. No payment or trade authority."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from time import sleep

from . import alpaca_paper, postgres, rc1_action_index, rc1_cash_scope, rc1_evidence, rc1_history, rc1_reference
from . import rc1_formation_inputs as inputs
from .planning import PlanningRefused, closing_calendar


def _uncontested(index, event, previous):
    day = event.session
    for offset in range((day - previous).days + 1):
        session = previous + timedelta(days=offset)
        index.require_complete_roles(session)
        for party in event.participants:
            if index.related(session, party.symbol, party.cusip) != ((event,) if session == day else ()):
                return False
    return True


@dataclass(frozen=True)
class Candidate:
    event: rc1_action_index.Event
    previous: date
    key: str
    evidence: rc1_cash_scope.Evidence | None

    def binding(self):
        result = dict(session=str(self.event.session), previous=str(self.previous), action=self.event.fingerprint)
        if self.evidence is not None:
            result.update(version=2, other_cash=list(self.evidence.other_cash), removal=self.evidence.removal)
        return result


def _candidates(panel, groups, *, legacy):
    dates = dict(zip(panel.days[260:], panel.days[259:-1], strict=True))
    stocks = {stock.asset.ticker: key for key, stock in panel.stocks.items()}
    if len(stocks) != len(panel.stocks):
        raise inputs.invalid()
    try:
        scope = None if legacy else rc1_cash_scope.Scope(groups)
        index = scope.index if scope else rc1_action_index.build(groups)
    except PlanningRefused:
        # Optional evidence cannot relax the normal history screen or replace a required mark.
        return
    rows = {row["id"]: row for row in groups["cash_mergers"]}
    partial = {e.session for e in index.events if legacy and e.kind == "cash_mergers"
               and (len(e.participants) != 2 or any(not p.symbol or not rc1_evidence.valid_cusip(p.cusip)
                                                   for p in e.participants))}
    for event in index.events:
        if event.kind != "cash_mergers" or event.session not in dates or len(event.participants) != 2:
            continue
        day, fp = event.session, event.fingerprint
        prior = dates[day]
        target, buyer = event.participants
        key = stocks.get(buyer.symbol)
        row = rows.get(str(event.identifier), {})
        rate = row.get("rate")
        if (not key or buyer.symbol == target.symbol or buyer.cusip == target.cusip
                or not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0
                or not row.keys() <= {"id", "effective_date", "ex_date", "process_date", "payable_date",
                                      "acquirer_symbol", "acquirer_cusip", "acquiree_symbol", "acquiree_cusip",
                                      "rate", "currency"} or row.get("currency") not in (None, "USD")
                or event.payable_date and event.payable_date < day
                or any(d is None or prior <= d <= day for d in partial)):
            continue
        stock = panel.stocks[key]
        breaks = [b for b in panel.boundaries.get(buyer.symbol, ()) if b.session == day]
        if (str(stock.asset.asset_id) != key or stock.first > prior or stock.asset.exchange not in rc1_evidence.VENUES
                or breaks != [rc1_history.Boundary(day, identity=fp)] or panel.events.get((day, key))):
            continue
        try:
            if scope:
                proof = scope.check(event, prior)
                if proof is not None:
                    yield Candidate(event, prior, key, proof)
            elif _uncontested(index, event, prior):
                yield Candidate(event, prior, key, None)
        except PlanningRefused:
            continue


def lookup_path(root, code):
    return root / "event-links" / ("buyer-" + sha256(code.encode()).hexdigest() + ".gz")


def _lookup(root, end, online, client, code, receipt, scope, earliest, matches):
    path = "/v2/assets/" + code
    scope = dict(scope, through=str(end), origin=alpaca_paper.PAPER_ORIGIN, path=path)
    if online and not receipt.exists():
        sleep(0.32)
        answer = client.request(path, allow_missing=True)
        inputs._save(receipt, dict(scope=scope, received=inputs.now().isoformat(), response=answer))
    if not receipt.is_file():
        raise inputs.invalid()
    record = inputs._load(receipt)
    try:
        received = datetime.fromisoformat(record["received"])
        answer = record["response"]
        if (record["scope"] != scope or received.tzinfo != timezone.utc or not earliest <= received <= inputs.now()):
            raise inputs.invalid()
    except (KeyError, TypeError, ValueError):
        raise inputs.invalid() from None
    if not matches(answer) or {"error", "errors"} & answer.keys():
        return False
    for name in ("reference", "event-links"):
        reader = rc1_reference.Reader(root / name, end, None, None)
        request = scope["origin"], path, None
        if reader.location(*request)[1].exists():
            saved = reader.read(*request)
            if (not matches(saved) or {"error", "errors"} & saved.keys()
                    or saved["id"] != answer["id"] or saved["exchange"] != answer["exchange"]):
                raise inputs.invalid()
    return True


def _absent(root, panel, online, client, use, acquisition, earliest, universe, benchmarks):
    target, _ = use.event.participants
    code = target.cusip
    if target.symbol in benchmarks or any(a.ticker == target.symbol for a in universe):
        return False

    def matches(answer):
        if not isinstance(answer, dict):
            return False
        identifier = alpaca_paper.parse_nonzero_uuid(answer.get("id"))
        return (identifier and str(identifier) == answer["id"]
                and answer.get("status") == "inactive" and answer.get("class") == "us_equity"
                and answer.get("symbol") == target.symbol and answer.get("cusip", code) == code
                and isinstance(answer.get("exchange"), str) and answer["exchange"] in rc1_evidence.VENUES
                and all(a.asset_id != identifier for a in universe)
                and all(s.asset.asset_id != identifier and s.asset.ticker != target.symbol
                        for s in panel.stocks.values()))

    scope = dict(removed=use.binding(), security=use.key, acquisition=acquisition)
    receipt = root / "event-links" / ("removed-" + use.event.fingerprint + ".gz")
    return _lookup(root, panel.days[-1], online, client, code, receipt, scope, earliest, matches)


def capture(root, panel, groups, source, client, benchmarks=()):
    online = source is not None
    legacy = (root / "buyer-close-v1").exists()
    if legacy and (online or (root / "buyer-close-v2").exists()):
        raise inputs.invalid()
    receipt = root / ("buyer-close-v1" if legacy else "buyer-close-v2")
    if (not online and not receipt.exists()) or not groups.get("cash_mergers"):
        return {}
    start = root / "start.gz"
    initial = inputs._load(start)
    acquisition = sha256(start.read_bytes()).hexdigest()
    end = panel.days[-1]
    if initial["session"] != str(end):
        raise inputs.invalid()
    earliest = max(datetime.fromisoformat(initial["received"]),
                   closing_calendar(end).session_close(end).to_pydatetime())
    by_code = defaultdict(list)
    for candidate in _candidates(panel, groups, legacy=legacy):
        by_code[candidate.event.participants[1].cusip].append(candidate)
    eligible = {}
    universe = None
    for code, uses in sorted(by_code.items()):
        keys = {u.key for u in uses}
        if len(keys) != 1:
            continue
        key, = keys
        events = [u.binding() for u in sorted(uses, key=lambda u: u.event.session)]
        scope = dict(events=events, security=key, acquisition=acquisition)
        if not _lookup(root, end, online, client, code, lookup_path(root, code), scope, earliest,
                       lambda answer: rc1_evidence.matches(answer, panel.stocks[key].asset, code)):
            continue
        for use in uses:
            if use.evidence and use.evidence.removal:
                if universe is None:
                    universe = inputs.listings(initial, end)
                if not _absent(root, panel, online, client, use, acquisition, earliest, universe, benchmarks):
                    continue
            eligible[use.event.session, key] = use.event.fingerprint
    ordered = [(str(day), key, fp) for (day, key), fp in sorted(eligible.items())]
    inputs.freeze(receipt, sha256(postgres.canonical_json(ordered)).hexdigest().encode(), online)
    return eligible
