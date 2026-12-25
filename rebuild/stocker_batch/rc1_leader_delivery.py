"""Prove the first traded successor session separately from a merger's legal date."""

from datetime import date
from hashlib import sha256

from . import rc1_actions, rc1_evidence
from .alpaca_paper import parse_nonzero_uuid
from .planning import PlanningRefused, closing_calendar, session_input


def _require(value):
    if not value:
        raise PlanningRefused("RC1_LEADER_EXCHANGE_UNRESOLVED", "Check the first traded successor session")


def _parsed(value):
    try:
        return session_input(value)
    except ValueError:
        raise PlanningRefused("RC1_LEADER_EXCHANGE_UNRESOLVED", "Check the action date") from None


def events(groups, day: date, retiring: set[str]):
    """Select only today's processed, paid, equal-unit deliveries. Never change an event date."""
    selected = {}
    for row in groups.get("stock_mergers", ()):
        if (row.get("acquiree_symbol") not in retiring or row.get("process_date") != str(day)
                or row.get("effective_date") == str(day)):
            continue
        effective = _parsed(row.get("effective_date"))
        _require(effective < day and row.get("payable_date") == str(day)
                 and row.get("acquiree_rate") == row.get("acquirer_rate") == 1
                 and row.get("id") and row["id"] not in selected)
        selected[row["id"]] = rc1_actions.fingerprint("stock_mergers", row)
    return selected


def recheck(groups, day, reviews, delivery, root):
    """The terminal pin already covers the confirmation. Bind it to these exact captured rows."""
    if delivery is None:
        return {}
    from . import rc1_daily

    matched = events(groups, day, {r.source.ticker for r in reviews})
    _require(matched and matched == delivery["events"] and matched.keys() <= {str(r.provider_id) for r in reviews})
    effective = _date(groups, matched)
    _require(root is not None and effective == delivery["effective"])
    receipts = delivery["receipts"]
    _require(receipts.keys() == {str(d) for d in _sessions(effective, day) | {day}})
    for stamp, digest in receipts.items():
        _require(sha256(rc1_daily._receipt_bytes(root, session_input(stamp))).hexdigest() == digest)
    return matched


def _date(groups, events):
    dates = {r["effective_date"] for r in groups["stock_mergers"] if r["id"] in events}
    _require(len(dates) == 1)
    return dates.pop()


def _sessions(effective, day):
    calendar = closing_calendar(day)
    sessions = {calendar.previous_session(day).date()}
    start = _parsed(effective)
    sessions.update(d.date() for d in calendar.sessions_in_range(start, day) if start < d.date() < day)
    return sessions


def _conflicts(groups, names, codes, effective, day, events, *, prior=False):
    identities = {parse_nonzero_uuid(key) for key in events}
    start = _parsed(effective)
    for kind, rows in groups.items():
        for row in rows:
            if parse_nonzero_uuid(row.get("id")) in identities:
                _require(not prior and kind == "stock_mergers"
                         and rc1_actions.fingerprint(kind, row) == events.get(row["id"]))
                continue
            if not rc1_actions.overlaps(kind, row, names, codes):
                continue
            dates = {_parsed(row.get("ex_date") or row.get("effective_date"))}
            if kind != "cash_dividends":
                dates.add(_parsed(row.get("process_date")))
                if row.get("payable_date") is not None:
                    dates.add(_parsed(row["payable_date"]))
            _require(all(not start <= when <= day for when in dates))


def _history(catalog, prices, previous, exchanges):
    for exchange in exchanges:
        source, successor = exchange.source, exchange.successor
        entry = catalog.entries.get(source.asset_id)
        series = previous[source.asset_id]
        quote = prices.equities.get(source.ticker)
        bar = quote.bars[-1] if quote and quote.bars else None
        _require(successor.asset_id not in catalog.entries and entry and entry.asset == series.asset
                 and entry.decision.status == "eligible" and bar and bar.session == catalog.session
                 and bar.volume and bar.signal_close and bar in series.bars)


def prove(db, root, opening, inputs, plan, previous, day, reviews, delivered, reader):
    """Acquire new evidence only in the same-day simulation. Prior sessions are sealed inputs."""
    from . import rc1_collect, rc1_daily, rc1_review_evidence

    exchanges = [r for r in reviews if str(r.provider_id) in delivered]
    _require(len(exchanges) == len(delivered))
    names = {item.ticker for r in exchanges for item in (r.source, r.successor)}
    codes = {item.cusip for r in exchanges for item in (r.source, r.successor)}
    _require(not names.intersection(plan["action_tickers"].values()) and all(map(rc1_evidence.valid_cusip, codes)))
    ids = {item.asset_id for r in exchanges for item in (r.source, r.successor)}
    _require(all(i.asset_id not in ids and i.cusip not in codes and i.ticker not in names
                 for i in opening.listings.values()))
    (_, capture), seal = rc1_daily.verified_receipt(db, root, day, expected=inputs)
    _require(events(capture.groups, day, {r.source.ticker for r in exchanges}) == delivered)
    effective = _date(capture.groups, delivered)
    calendar = closing_calendar(day)
    pins = rc1_daily.publication_pins(db)
    _require(pins and effective >= str(calendar.previous_session(min(pins)).date()))
    receipts = {str(day): seal.hex()}
    _conflicts(capture.groups, names, codes, effective, day, delivered)
    for session in sorted(_sessions(effective, day)):
        _require(pins.get(session))
        (prices, past), digest = rc1_daily.verified_receipt(db, root, session, expected=pins[session])
        _history(rc1_collect.inventory(db, session)[0], prices, previous, exchanges)
        _conflicts(past.groups, names, codes, effective, day, delivered, prior=True)
        receipts[str(session)] = digest.hex()

    params = rc1_review_evidence.query(names, session_input(effective), day)
    fresh = reader.get(rc1_actions.PATH, params).get("corporate_actions")
    _require(isinstance(fresh, dict) and all(isinstance(rows, list) for rows in fresh.values()))
    rc1_actions.check_families(fresh)
    rc1_actions._validate(fresh, session_input(effective), day, set())
    _require(events(fresh, day, {r.source.ticker for r in exchanges}) == delivered)
    _conflicts(fresh, names, codes, effective, day, delivered)
    return dict(events=delivered, receipts=receipts, effective=effective)
