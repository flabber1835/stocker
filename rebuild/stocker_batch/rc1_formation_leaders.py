"""A surviving unheld leader can have a valid close outside the ranking window."""

from collections import defaultdict
from math import isfinite

from . import alpaca_paper, rc1_actions, rc1_evidence, rc1_history, rc1_reference
from . import rc1_formation_inputs as inputs
from .planning import PlanningRefused, session_input


ROLES = {"spin_offs": ("source", "new"), "stock_mergers": ("acquirer", "acquiree"),
         "stock_and_cash_mergers": ("acquirer", "acquiree")}


def capture(root, panel, groups, source, client):
    confirmed = _capture(root, panel, groups, source, client, origin=False)
    confirmed.update(_capture(root, panel, groups, source, client, origin=True))
    return confirmed


def _capture(root, panel, groups, source, client, *, origin):
    receipt = root / ("origin-leader-proof" if origin else "leader-proof")
    if source is None and not receipt.exists():
        return {}
    sessions = set(panel.days[260:300] if origin else panel.days[300:])
    # Opening distribution records begin after the origin. Check the raw groups before that.
    dividends = {(row.get("symbol"), row.get("ex_date"))
                 for row in groups.get("cash_dividends", ())} if origin else set()
    reader = rc1_reference.Reader(root / "event-links", panel.days[-1], source, client)
    assets = {stock.asset.ticker: key for key, stock in panel.stocks.items()}
    candidates = defaultdict(list)
    for kind, (role, other) in ROLES.items():
        for row in groups.get(kind, ()):
            ticker = row.get(role + "_symbol")
            when = row.get("ex_date") if kind == "spin_offs" else row.get("effective_date")
            if ticker not in assets or not when:
                continue
            day = session_input(when)
            if day in sessions and (ticker, str(day)) not in dividends:
                candidates[day, assets[ticker]].append((kind, row, role, other))

    confirmed = {}
    for (day, key), rows in sorted(candidates.items()):
        stock = panel.stocks[key]
        ticker = stock.asset.ticker
        boundaries = [b for b in panel.boundaries.get(ticker, ()) if b.session == day]
        if len(rows) != 1 or len(boundaries) != 1 or panel.events.get((day, key)):
            continue
        kind, row, role, other = rows[0]
        code = row.get(role + "_cusip")
        counterpart = row.get(other + "_cusip")
        if (boundaries[0].identity != rc1_actions.fingerprint(kind, row)
                or not alpaca_paper.parse_nonzero_uuid(row.get("id"))
                or any(row.get(k) not in (None, str(day)) for k in ("ex_date", "effective_date"))
                or not row.get(other + "_symbol") or row[other + "_symbol"] == ticker
                or not rc1_evidence.valid_cusip(code) or not rc1_evidence.valid_cusip(counterpart)
                or code == counterpart or str(stock.asset.asset_id) != key or stock.first >= day):
            continue
        record = reader.read(alpaca_paper.PAPER_ORIGIN, "/v2/assets/" + code, None)
        if rc1_evidence.matches(record, stock.asset, code):
            confirmed[day, key] = rc1_actions.fingerprint(kind, row)
    inputs.freeze(receipt, reader.digest.hexdigest().encode(), source is not None)
    return confirmed


def _invalid():
    return PlanningRefused("RC1_CONTINUING_LEADER_UNPROVEN", "Verify the continuing leader and both closes")


def require_trades(rows, end, day, previous, current):
    """Ordinary prior-leader returns need traded prices even after a name leaves the rankings."""
    for key in previous.keys() & current.keys():
        bar = rows[key].bars[end] if key in rows else None
        if not bar or bar.session != day or not bar.volume or bar.signal_close != current[key]:
            raise _invalid()


def complete(panel, end, previous, window, book):
    require_trades(panel.stocks, end, panel.days[end], previous.prices, window.prices)
    if previous.prices.keys() <= window.prices.keys():
        return window, []
    if previous.session != panel.days[end - 1] or window.session != panel.days[end]:
        raise _invalid()
    occupied = {lot.security_id for lot in (*book.holdings, *book.entries)}
    prices, used = complete_prices(panel, end, previous.prices, window.prices, occupied)
    return window.model_copy(update={"prices": prices}), used


def complete_prices(panel, end, previous, current, occupied):
    day = panel.days[end]
    prices, used = dict(current), []
    for key in sorted(previous.keys() - current.keys()):
        fingerprint = panel.continuing.get((day, key))
        if not fingerprint or key in occupied or key not in panel.stocks:
            raise _invalid()
        before, today = panel.stocks[key].bars[end - 1:end + 1]
        if (not before or not today or before.session != panel.days[end - 1] or today.session != day
                or not before.volume or not today.volume or not before.signal_close or not today.signal_close
                or before.signal_close != previous[key]):
            raise _invalid()
        factor = (today.signal_close / float(today.raw_close)) / (before.signal_close / float(before.raw_close))
        if not isfinite(factor) or abs(factor - 1) > rc1_history.TOLERANCE:
            raise _invalid()
        prices[key] = today.signal_close
        used.append(dict(security=key, action=fingerprint, signal=today.signal_close))
    return prices, used
