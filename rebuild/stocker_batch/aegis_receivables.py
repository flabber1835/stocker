"""Market-only rights from a terminal cash event. A schedule is not a broker receipt."""

from dataclasses import replace
from decimal import Decimal

from . import aegis_actions as terms, rc1_actions, v3_actions
from .aegis_books import require
from .planning import session_input


def _signature(kind, row):
    # Processing and payment may be published later. Economic terms cannot change.
    return rc1_actions.fingerprint(kind, {k: v for k, v in row.items() if k not in ("process_date", "payable_date")})


def _match(asset, effective, kind, row, rate):
    if kind != "stock_mergers":
        require(terms._positive(row.get("rate")) == rate and row.get("currency") in (None, "USD"))
    if kind in ("cash_mergers", "stock_mergers"):
        ratio = terms.merger(effective, kind, row)
        require(kind != "stock_mergers" or ratio == rate)
        terms._party(asset, row, "acquiree")
        require(row.get("effective_date") == str(effective))
    else:
        terms._payment(asset, effective, row, terminal=True)
        require(row["special"] and not row["foreign"] and row.get("record_date") == str(effective)
                and row.get("ex_date") == str(effective))
    if row.get("payable_date"):
        terms._delay(effective, row, True)


def announced(snapshot, day, previous, current, entitlements):
    """Compare an effective-day payment schedule with its exact undated announcement."""
    replacements = {}
    for kind, field, symbol, index in (("cash_mergers", "effective_date", "acquiree_symbol", 1),
                                       ("cash_dividends", "ex_date", "symbol", 2)):
        for row in current.groups.get(kind, ()):
            name = row.get(symbol)
            if (row.get(field) != str(day) or not row.get("payable_date")
                    or name not in entitlements or not entitlements[name][index]):
                continue
            proof = entitlements[name]
            # Match identity and payment semantics before allowing any comparison.
            _match(dict(ticker=name, cusip=proof[0]), day, kind, row, proof[index])
            # A missing property and an explicit null are both undated. All
            # other fields, including id and process date, must be identical.
            omitted = {k: v for k, v in row.items() if k != "payable_date"}
            for old in (omitted, dict(omitted, payable_date=None)):
                key = rc1_actions.fingerprint(kind, old)
                require(key not in replacements)
                replacements[key] = kind, row
    if not replacements:
        return snapshot, previous

    def compared(kind, row):
        return replacements.get(rc1_actions.fingerprint(kind, row), (kind, row))[1]

    def watched(term):
        pair = replacements.get(term["fingerprint"])
        if pair is None:
            return term
        family, row = pair
        require(term["event"] == row["id"] and term["due"] == str(day)
                and term["processed"] == row["process_date"])
        return dict(term, fingerprint=rc1_actions.fingerprint(family, row))

    groups = previous.groups.copy()
    for kind in {"cash_mergers", "cash_dividends"} & groups.keys():
        groups[kind] = [compared(kind, row) for row in groups[kind]]
    watches = {key: [watched(term) for term in terms] for key, terms in snapshot.get("announcements", {}).items()}
    return dict(snapshot, announcements=watches), replace(previous, groups=groups)


def components(asset, day, principal, additional, record, companion, previous, current):
    """An independent distribution is distinct from the quoted merger amount."""
    sid = asset["sid"]
    rights, extra, payments = {}, (), {}

    def add(key, kind, rate, row):
        if row is not None:
            _match(asset, day, kind, row, rate)
        rights[key] = dict(sid=sid, ticker=asset["ticker"], cusip=asset["cusip"], effective=str(day),
                           family=kind, rate=str(rate), payable=row.get("payable_date") if row else None,
                           signature=_signature(kind, row) if row else None)

    add("deal:" + sid, "cash_mergers", principal, record)
    if additional:
        terms._positive(additional)
        # A separately earned earlier right must not be included a second time.
        for capture in (previous, current):
            for row in capture.groups.get("cash_dividends", ()):
                if row.get("rate") == additional and row.get("ex_date") != str(day):
                    require(not rc1_actions.overlaps("cash_dividends", row, {asset["ticker"]}, {asset["cusip"]}))
        if companion:
            require(record is None or companion["id"] != record["id"])
        source = "extra:" + sid
        add(source, "cash_dividends", additional, companion)
        extra = (v3_actions.Dividend(security_id=sid, source=source, per_share=additional),)
        payments[source] = rights[source]["payable"]
    else:
        require(companion is None)
    return extra, rights, payments


def stock_schedule(asset, effective, event, row):
    """Keep estimated cash in lieu in NAV until the verified payable close."""
    kind = "stock_mergers"
    _match(asset, effective, kind, row, event.ratio)
    return dict(sid=asset["sid"], ticker=asset["ticker"], cusip=asset["cusip"], effective=str(effective),
                family=kind, rate=str(event.ratio), payable=row.get("payable_date"), signature=_signature(kind, row))


def _find(right, capture):
    kind = right["family"]
    date_field, _ = rc1_actions.ACTION_FAMILIES[kind]
    prefix = "acquiree_" if kind in ("cash_mergers", "stock_mergers") else ""
    rows = [r for r in capture.groups.get(kind, ()) if r.get(date_field) == right["effective"]
            and (r.get(prefix + "symbol") == right["ticker"] or r.get(prefix + "cusip") == right["cusip"])]
    require(len(rows) <= 1)
    if rows:
        row, = rows
        _match(right, session_input(right["effective"]), kind, row, Decimal(right["rate"]))
        if right["signature"] is not None:
            require(_signature(kind, row) == right["signature"])
        return row


def update(snapshot, previous, current):
    """Permit only new corroboration or a proved schedule for an accrued undated right.

    Suppress that pair in the prior-change comparison only. All unrelated changes
    still pass through the usual checks, and raw captures remain immutable.
    """
    ledger = snapshot.get("receivables", {}).copy()
    payments, allowed = {}, set()
    for key, right in ledger.items():
        now = _find(right, current)
        if now is None:
            continue
        if right["payable"]:
            require(now.get("payable_date") == right["payable"])
            continue
        date = now.get("payable_date")
        if not date and right["signature"] is not None:
            continue
        prior = _find(right, previous)
        family = right["family"]
        if prior is not None:
            require(not prior.get("payable_date") and _signature(family, prior) == _signature(family, now))
            allowed.add(rc1_actions.fingerprint(family, prior))
        allowed.add(rc1_actions.fingerprint(family, now))
        ledger[key] = dict(right, payable=date, signature=_signature(family, now))
        if family == "cash_dividends":
            payments[key] = date

    def unchanged(capture):
        if not allowed:
            return capture
        groups = {kind: [row for row in rows if rc1_actions.fingerprint(kind, row) not in allowed]
                  for kind, rows in capture.groups.items()}
        return replace(capture, groups=groups)

    return ledger, payments, unchanged(previous), unchanged(current)
