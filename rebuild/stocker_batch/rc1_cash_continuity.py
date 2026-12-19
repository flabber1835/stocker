"""Verify one continuing cash buyer's price eligibility. No payment or trade authority."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from time import sleep

from . import alpaca_paper, postgres, rc1_action_index, rc1_actions, rc1_evidence, rc1_history, rc1_reference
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


def _candidates(panel, groups):
    dates = dict(zip(panel.days[260:], panel.days[259:-1], strict=True))
    stocks = {stock.asset.ticker: key for key, stock in panel.stocks.items()}
    if len(stocks) != len(panel.stocks):
        raise inputs.invalid()
    try:
        index = rc1_action_index.build(groups)
    except PlanningRefused:
        # Optional evidence cannot relax the normal history screen or replace a required mark.
        return
    rows = {row["id"]: row for row in groups["cash_mergers"]}
    partial = {e.session for e in index.events if e.kind == "cash_mergers"
               and (len(e.participants) != 2 or any(not p.symbol or not rc1_evidence.valid_cusip(p.cusip)
                                                   for p in e.participants))}
    for event in index.events:
        if event.kind != "cash_mergers" or event.session not in dates or event.session in partial:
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
            if _uncontested(index, event, prior):
                yield day, prior, key, buyer.cusip, fp
        except PlanningRefused:
            continue


def lookup_path(root, code):
    return root / "event-links" / ("buyer-" + sha256(code.encode()).hexdigest() + ".gz")


def _lookup(root, panel, online, client, key, code, uses, acquisition, earliest):
    path = "/v2/assets/" + code
    events = [dict(session=str(day), previous=str(prior), action=fp) for day, prior, _, fp in sorted(uses)]
    scope = dict(events=events, security=key, through=str(panel.days[-1]),
                 origin=alpaca_paper.PAPER_ORIGIN, path=path, acquisition=acquisition)
    receipt = lookup_path(root, code)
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
    asset = panel.stocks[key].asset
    if not rc1_evidence.matches(answer, asset, code) or {"error", "errors"} & answer.keys():
        return False
    for name in ("reference", "event-links"):
        reader = rc1_reference.Reader(root / name, panel.days[-1], None, None)
        request = scope["origin"], path, None
        if reader.location(*request)[1].exists():
            saved = reader.read(*request)
            if not rc1_evidence.matches(saved, asset, code) or {"error", "errors"} & saved.keys():
                raise inputs.invalid()
    return True


def capture(root, panel, groups, source, client):
    receipt = root / "buyer-close-v1"
    online = source is not None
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
    for day, prior, key, code, fp in _candidates(panel, groups):
        by_code[code].append((day, prior, key, fp))
    eligible = {}
    for code, uses in sorted(by_code.items()):
        keys = {key for _, _, key, _ in uses}
        if len(keys) != 1:
            continue
        key, = keys
        if _lookup(root, panel, online, client, key, code, uses, acquisition, earliest):
            eligible.update({(day, key): fp for day, _, _, fp in uses})
    ordered = [(str(day), key, fp) for (day, key), fp in sorted(eligible.items())]
    inputs.freeze(receipt, sha256(postgres.canonical_json(ordered)).hexdigest().encode(), online)
    return eligible
