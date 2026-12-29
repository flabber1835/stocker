"""Map a native, digest-checked Testudo observation onto the v7 price and ID basis."""

from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
from math import isfinite

from . import aegis_actions, aegis_cash, aegis_issuer, aegis_links, aegis_notices, aegis_transforms
from . import aegis_receivables, rc1_actions, rc1_event_parser, rc1_evidence, rc1_history, rc1_prices
from . import ranking_window, testudo_collection, v3_actions, wealth_v3
from .aegis_books import CrossSection, lots, require, split_event
from .planning import PlanningRefused, adjacent_sessions, closing_calendar, session_input


def _dividend(asset, day, record, decision):
    rc1_event_parser._payment(record, day)
    payable = session_input(record["payable_date"])
    require(record.get("symbol") == asset["ticker"] and record["ex_date"] == str(day)
            and asset.get("cusip") and record.get("cusip") == asset["cusip"]
            and not record["foreign"] and not record["special"] and not record.get("stock_movements")
            and payable > day and not rc1_event_parser.depositary(decision))
    source = "cash-" + str(day) + "-" + asset["sid"]
    return v3_actions.Dividend(security_id=asset["sid"], source=source, per_share=record["rate"]), str(payable)


def _events(asset, day, terms, owned, required, decision, *, exact=None):
    events, releases = [], {}
    ratio = Decimal(1)
    reset = False
    for kind, record in terms:
        if kind == "cash_dividends":
            if owned:
                dividend, payable = _dividend(asset, day, record, decision)
                require(not releases)
                events.append(dividend)
                releases[dividend.source] = payable
        elif kind in ("forward_splits", "reverse_splits"):
            code = record.get("old_cusip", record.get("cusip"))
            if (record.get("symbol") != asset["ticker"] or rc1_history.split_identity_conflict(record)
                    or not code or (asset.get("cusip") and code != asset["cusip"])):
                require(not required)
                reset = True
                continue
            require(ratio == 1 and record["ex_date"] == str(day) and (not required or asset.get("cusip")))
            ratio = rc1_history.split_ratio(record)
            require(ratio and ratio != 1 and (ratio < 1) == (kind == "reverse_splits"))
            if owned:
                events.append(split_event(asset["sid"], ratio, exact))
        else:
            # Do not invent a conversion rate, payment, forced sale or a successor.
            require(not required)
            reset = True
    require(not releases or ratio == 1)
    return events, releases, float(ratio), reset


def _actions(snapshot, day, actions, previous, assets, required, carry, changes=None, *, overlap=None):
    prior = date.fromisoformat(snapshot["session"])
    names = {x["ticker"] for x in assets.values() if x["sid"] in required}
    by_code = {x["cusip"]: x["ticker"] for x in assets.values() if x.get("cusip")}
    require(len(by_code) == sum(bool(x.get("cusip")) for x in assets.values()))
    codes = {k for k, v in by_code.items() if v in names}
    tracked = {row["ticker"] for row in assets.values()}
    for name, target, _, record, _ in (changes or {}).values():
        tracked.add(name)
        if target in names:
            names.add(name)
            codes.add(record["old_cusip"])
    rc1_actions.check_families(previous.groups)
    rc1_actions.check_interval(actions.groups, prior, day, names, codes)
    index = defaultdict(list)

    def terms(capture):
        for kind, rows in capture.groups.items():
            field, _ = rc1_actions.ACTION_FAMILIES[kind]
            for record in rows:
                if field:
                    try:
                        session_input(record.get(field))
                    except ValueError:
                        if not tracked.isdisjoint(aegis_notices.affected(kind, record, by_code)):
                            raise PlanningRefused("AEGIS_ACTION_DATE", "Verify the tracked economic date") from None
                        continue
                when = record.get("ex_date") or record.get("effective_date") or record["process_date"]
                if when <= str(day) and (when > str(prior) or record["process_date"] >= str(actions.start)):
                    yield rc1_actions.fingerprint(kind, record), (when, kind, record)

    before, now = dict(terms(previous)), dict(terms(actions))
    testudo_collection.check_earlier(prior, names, codes, actions if overlap is None else overlap, previous)
    testudo_collection.check_announced(prior, day, names, codes, actions, previous, carry=carry)
    for symbol in aegis_notices.missing_due(snapshot.get("announcements", {}), assets, day, now):
        require(symbol not in names)
        index[symbol].append(("reset", {}))
    for key, (when, kind, record) in {**before, **now}.items():
        if when <= str(prior) and (key in now and key in before or kind == "cash_dividends"):
            continue
        affected = aegis_notices.affected(kind, record, by_code)
        if key not in now or when != str(day):
            # Changed history or missing due terms. Never rank across the break.
            require(affected.isdisjoint(names))
            kind = "reset"
        for name in affected:
            index[name].append((kind, record))
    return index


def _new(key, item, prior=None):
    row = dict(ticker=item.asset.ticker, issuer="UNRESOLVED:" + key, sid=key,
               figi=[item.decision.composite, item.decision.share_class],
               scale=1., closes=[None] * 254, dollars=[0.] * 20, raw=None)
    if prior is not None:
        require(prior["ticker"] == row["ticker"] and prior["figi"] == row["figi"]
                and all(row["figi"]) and not prior["issuer"].startswith("UNRESOLVED:"))
        row.update(sid=prior["sid"], issuer=prior["issuer"], cusip=prior.get("cusip"))
        for field in ("issuer_evidence", "issuer_conflict", "issuer_successor"):
            if field in prior:
                row[field] = prior[field]
    return row


def _update(old, quote, day, ratio, reset, required):
    bar, = quote.bars
    rc1_prices.check_opening(quote.raw_open, quote.signal_open, bar)
    valid = bar is not None and bar.session == day and bar.volume and bar.volume > 0 and bar.signal_close
    require(valid or not required)
    if (not valid and old["raw"] and old["raw"] >= 1 and old["dollars"][-1] >= 5e6
            and sum(old["dollars"]) >= 4e8 and None not in old["closes"][-ranking_window.LOOKBACK:]):
        raise PlanningRefused("AEGIS_EQUITY_COVERAGE", f"Verify the liquid listing mark for {old['ticker']}")
    scale = old["scale"] * ratio
    current = float(bar.raw_close) if valid else None
    volume = current * bar.volume if valid else 0.
    mark = current * scale if valid else None
    if valid:
        require(isfinite(volume) and isfinite(mark) and mark > 0 and bar.signal_close == current)
    closes = [None] * 253 if reset else old["closes"][1:]
    dollars = [0.] * 19 if reset else old["dollars"][1:]
    asset = dict(old, raw=current, scale=scale, closes=[*closes, mark], dollars=[*dollars, volume])
    if not required:
        return asset, None
    require(quote.raw_open and quote.raw_open == quote.signal_open)
    with localcontext() as ctx:
        ctx.prec = 64
        opening = wealth_v3.Quote(raw_open=quote.raw_open, signal_open=quote.raw_open * Decimal(str(scale)))
    return asset, opening


def _unbound_rename(snapshot, obs, key, item, names, completed, cusips):
    """Use the action code as a conflict hint only. It cannot establish continuity."""
    old = snapshot["assets"][key]
    ids, figis = {old["sid"], key}, set(old["figi"])
    dormant = snapshot.get("identities", {})
    require(key not in cusips and key not in dormant and "issuer_conflict" not in old
            and "issuer_successor" not in old
            and old["issuer"] not in aegis_issuer.quarantined(snapshot["assets"], dormant))
    candidates = [row for row in obs.actions.groups.get("name_changes", ())
                  if row.get("old_symbol") == old["ticker"] and row.get("new_symbol") == item.asset.ticker
                  and row.get("process_date") == str(obs.receipt.session)]
    require(len(candidates) == 1)
    code = candidates[0].get("old_cusip")
    require(rc1_evidence.valid_cusip(code) and code not in cusips.values()
            and all(value[0] != code for value in completed.values()))
    for identity in (snapshot["assets"], dormant):
        for other, row in identity.items():
            if other != key:
                require(other not in ids and row["sid"] not in ids and row["ticker"] not in names
                        and row.get("cusip") != code and figis.isdisjoint(row["figi"]))
    for other, entry in obs.catalog.entries.items():
        if str(other) != key:
            require(str(other) not in ids and entry.asset.ticker not in names
                    and figis.isdisjoint((entry.decision.composite, entry.decision.share_class)))
    for right in snapshot.get("receivables", {}).values():
        require(right["sid"] not in ids and right["ticker"] not in names and right["cusip"] != code)
    return code


def _restart_unowned(snapshot, obs, key, item, required, completed, cusips, previous):
    """A same-UUID untracked rename can warm from zero without inheriting economic history."""
    old = snapshot["assets"][key]
    sid, code, ticker = old["sid"], old.get("cusip"), item.asset.ticker
    names = {old["ticker"], ticker}
    ids = {sid, key}
    require(ids.isdisjoint(required) and names.isdisjoint(completed)
            and item.decision.status == "eligible" and all(old["figi"])
            and old["figi"] == [item.decision.composite, item.decision.share_class])
    for portfolio in snapshot["books"].values():
        book = portfolio.book
        require(not any(v.security_id in ids for v in (*book.claims, *book.cooling))
                and (not book.preference or book.preference.security_id not in ids))
    if code is None:
        code = _unbound_rename(snapshot, obs, key, item, names, completed, cusips)
    else:
        require(rc1_evidence.valid_cusip(code))
    day = obs.receipt.session

    def related(capture):
        return [(kind, row) for kind, rows in capture.groups.items() for row in rows
                if (row.get("ex_date") or row.get("effective_date") or row["process_date"]) == str(day)
                and rc1_actions.overlaps(kind, row, names, {code})]

    related_today = related(obs.actions)
    require(len(related_today) == 1)
    kind, row = related_today[0]
    require(kind == "name_changes" and row.get("old_symbol") == old["ticker"] and row.get("new_symbol") == ticker
            and row.get("old_cusip") == row.get("new_cusip") == code and aegis_links._change(day, kind, row) == 1)
    if old.get("cusip") is None:
        fingerprint = rc1_actions.fingerprint(kind, row)
        require(all(rc1_actions.fingerprint(k, r) == fingerprint for k, r in related(previous))
                and all(term["due"] > str(day) or term["fingerprint"] == fingerprint
                        for term in snapshot.get("announcements", {}).get(key, ())))
    return _new(key, item)


def roll(snapshot, observation, previous, *, adjustments=None, cusips=None, completed=None, reference=None,
         entitlements=None, legacy_schedule=False, legacy_model=False, _amendments=None):
    prior = date.fromisoformat(snapshot["session"])
    day = observation.receipt.session
    adjacent_sessions(closing_calendar(day), day, prior)
    require(observation.receipt.version == "rc1-daily-1" and observation.catalog.session == day
            and not observation.catalog.missing and tuple(observation.prices.sessions) == (day,))
    native = any(v is not None for v in (adjustments, cusips, completed, reference, entitlements))
    require(entitlements is not None or not snapshot.get("receivables"))
    eligible = {str(k): v for k, v in observation.eligible.items()}
    required = {l.security_id for p in snapshot["books"].values() for l in lots(p.book)}
    owned = {l.security_id for p in snapshot["books"].values() for l in p.book.holdings}
    required.update(snapshot["prices"])
    changes = {}
    if native:
        snapshot, changes = aegis_links.prepare(snapshot, observation, eligible, required, cusips or {}, reference)
    retired = snapshot.get("identities", {})
    assets = snapshot["assets"].copy()
    for asset_id, item in observation.eligible.items():
        key = str(asset_id)
        if key not in assets:
            assets[key] = _new(key, item, retired.get(key))
        elif native and item.asset.ticker != assets[key]["ticker"]:
            assets[key] = _restart_unowned(snapshot, observation, key, item, required, completed or {},
                                           cusips or {}, previous)
        require(item.asset.asset_id == asset_id and item.asset.ticker == assets[key]["ticker"]
                and assets[key]["figi"] == [item.decision.composite, item.decision.share_class])
    if reference is None:
        assets = aegis_issuer.supplement(observation, eligible, assets)
    else:
        assets = aegis_issuer.supplement(observation, eligible, assets, reference=reference, legacy_model=legacy_model)
    aegis_transforms.bind(assets, cusips)
    ledger, payments, earlier, current = aegis_receivables.update(snapshot, previous, observation.actions)
    comparison = snapshot
    if entitlements and not legacy_schedule:
        proofs = {v["ticker"]: entitlements[v["ticker"]] for v in assets.values()
                  if v["sid"] in required and v["ticker"] in entitlements}
        if proofs:
            comparison, earlier = aegis_receivables.announced(snapshot, day, earlier, current, proofs)
    # Only the overlap comparison can use the reviewed projection. Keep the
    # original terms for every actual event, payment and notice.
    overlap = current if _amendments is None else _amendments.project(current)
    actions = _actions(comparison, day, current, earlier, assets, required,
                       aegis_notices.carried(comparison, required), changes, overlap=overlap)
    aegis_links.check(changes, actions)
    deals = aegis_cash.resolve(snapshot, observation, previous, eligible, actions)
    # A sale does not extinguish an accrued dividend. Check the remaining claim until payment.
    claims = {c.security_id for p in snapshot["books"].values() for c in p.book.claims} - required
    if claims:
        issuers = [v for v in (*assets.values(), *retired.values()) if v["sid"] in claims]
        testudo_collection.check_earlier(prior, {v["ticker"] for v in issuers},
                                        {v["cusip"] for v in issuers if v.get("cusip")},
                                        overlap, earlier)
    updated, quotes, events = {}, {}, {}
    consumed = set()
    if native:
        events, consumed, new, dates = aegis_transforms.resolve(
            snapshot, observation, previous, assets, eligible, required, owned, actions, completed or {},
            entitlements=entitlements, legacy_model=legacy_model)
        require(events.keys().isdisjoint(deals) and ledger.keys().isdisjoint(new)
                and payments.keys().isdisjoint(dates))
        ledger.update(new)
        payments.update(dates)
    events.update((sid, (deal,)) for sid, deal in deals.items())
    terminals = {sid for sid, rows in events.items()
                 if isinstance(rows[0], (v3_actions.CashDeal, v3_actions.Conversion))}
    for key, item in eligible.items():
        old = assets[key]
        symbol, sid = old["ticker"], old["sid"]
        if sid in terminals:
            require(key in snapshot["assets"])
            continue
        terms = () if symbol in consumed else actions.get(symbol, ())
        quote = observation.prices.equities[symbol]
        exact = None
        if key in changes:
            _, _, kind, record, factor = changes[key]
            if factor != 1 and not legacy_model:
                exact = aegis_actions.split_terms(day, kind, record)
            news = [split_event(sid, factor, exact)] if sid in owned and factor != 1 else []
            releases, ratio, reset = {}, float(factor), False
        elif native and sid in owned and terms and all(kind == "cash_dividends" for kind, _ in terms):
            require(quote.bars[0] is not None)
            news, releases = aegis_actions.dividends(old, day, [row for _, row in terms], item.decision,
                                                    (adjustments or {}).get(symbol), quote.bars[0].raw_close)
            ratio, reset = 1., False
        else:
            if native:
                try:
                    for kind, record in terms:
                        if legacy_model:
                            aegis_actions.split(day, kind, record)
                        elif kind in ("forward_splits", "reverse_splits"):
                            exact = aegis_actions.split_terms(day, kind, record)
                except (ValueError, ArithmeticError):
                    require(sid not in required)
                    terms = (("reset", {}),)
            news, releases, ratio, reset = _events(old, day, terms, sid in owned, sid in required, item.decision,
                                                   exact=exact)
        value, opening = _update(old, quote, day, ratio, reset, sid in required)
        updated[key] = value
        if opening:
            quotes[sid] = opening
        if news:
            require(sid not in events and payments.keys().isdisjoint(releases))
            events[sid] = tuple(news)
            payments.update(releases)
    require(deals.keys() <= owned and quotes.keys() == required - terminals)
    identities = aegis_notices.dormant(snapshot, updated)
    notices, future = aegis_notices.track(snapshot, day, {**identities, **updated}, previous, observation.actions)
    unsupported = defaultdict(list)
    for (key, due), terms in future.items():
        if key in updated:
            try:
                _events(updated[key], due, terms, True, True, eligible[key].decision)
            except (ValueError, KeyError, ArithmeticError, TypeError):
                unsupported[key].append((str(due), all(k == "cash_dividends" for k, _ in terms)))
    unverified = ()
    if entitlements is not None:
        unverified = tuple(sorted(x["ticker"] for x in snapshot["assets"].values()
                                  if x["ticker"] not in entitlements and x["sid"] in snapshot["prices"]
                                  and any(isinstance(e, v3_actions.CashDeal) for e in events.get(x["sid"], ()))))
    return CrossSection(updated, quotes, events, payments, identities, notices, unsupported,
                        ledger if entitlements is not None else None, unverified)
