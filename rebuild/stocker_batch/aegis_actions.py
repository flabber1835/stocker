"""Dated Alpaca actions for shadow portfolios. No reads, broker credits or live assumptions."""

from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
import re

from . import rc1_action_index, rc1_actions, rc1_event_parser, rc1_event_terms, rc1_evidence, v3_actions
from .aegis_books import require
from .planning import closing_calendar, session_input


def _positive(value):
    require(isinstance(value, Decimal) and value.is_finite() and value > 0)
    return value


def _party(asset, record, role):
    prefix = role + "_" if role else ""
    require(record.get(prefix + "symbol") == asset["ticker"]
            and rc1_evidence.valid_cusip(asset.get("cusip"))
            and record.get(prefix + "cusip") == asset["cusip"])


def _proof(asset, adjustment, close):
    """Compare one genuine US listing on adjacent sessions, with no other same-day action."""
    require(adjustment is not None and len(adjustment) == 4)
    before, today, adjusted, current = map(_positive, adjustment)
    require(before == Decimal(str(asset["raw"])) and current == today == close and adjusted <= before)
    return before - adjusted


def _payment(asset, day, record, *, terminal=False):
    _party(asset, record, "")
    currency = record.get("currency")
    # A foreign currency label alone never determines USD value. Check a separate US adjustment below.
    foreign_unit = currency not in (None, "USD")
    if foreign_unit:
        require(record.get("foreign") is True and isinstance(currency, str) and re.fullmatch("[A-Z]{3}", currency))
    if terminal and not record.get("payable_date"):
        # The separate completion evidence binds this right. Do not invent a
        # date just to pass the ordinary dividend parser.
        require(record.get("payable_date") is None and record.get("special") is True
                and record.get("foreign") is False and not foreign_unit and not record.get("sub_type")
                and not any(record.get(f"due_bill_{field}_date") for field in ("on", "off", "redemption"))
                and (record.get("declaration_date") is None or session_input(record["declaration_date"]) <= day))
    else:
        rc1_event_parser._payment(dict(record, currency=None) if foreign_unit else record, day)
    require(rc1_action_index._event("cash_dividends", record).session == day
            and (terminal or session_input(record["payable_date"]) > day)
            and record.keys() <= {"id", "symbol", "cusip", "rate", "special", "foreign", "currency",
                                  "record_date", "ex_date", "payable_date", "effective_date", "process_date",
                                  "declaration_date", "sub_type", "due_bill_on_date", "due_bill_off_date",
                                  "due_bill_redemption_date"})


def dividends(asset, day, records, decision, adjustment=None, close=None):
    """Accept a uniquely corroborated amount, including a publisher's total and component rows."""
    require(records and not rc1_event_parser.depositary(decision))
    for row in records:
        _payment(asset, day, row)
    require(len(set(row["id"] for row in records)) == len(records))
    first = records[0]
    prefix = "cash-" + str(day) + "-" + asset["sid"]
    exceptional = len(records) > 1 or first["special"] or first["foreign"]
    if exceptional or adjustment is not None:
        observed = _proof(asset, adjustment, close)
        if exceptional:
            require(observed > 0 and first.get("record_date")
                    and all(r.get("record_date") == first["record_date"] for r in records))
        groups = {}
        for row in records:
            key = (row["payable_date"], row["foreign"], row["special"], row.get("currency"))
            groups.setdefault(key, []).append(row)
        if len(groups) < len(records):
            # Two ordinary same-date amounts are not evidence of two independent payments.
            # A repeated identical amount or an unconfirmed sum still requires more evidence.
            require(len(groups) == 1 and len({r["rate"] for r in records}) == len(records))
            require(sum(abs(r["rate"] - observed) < Decimal(".005") for r in records) == 1)
            records = [max(records, key=lambda row: row["rate"])]
        with localcontext() as ctx:
            ctx.prec = 64
            total = sum(r["rate"] for r in records)
            require(total < Decimal(str(asset["raw"])) and abs(total - observed) < Decimal(".005"))
        if any(r.get("currency") not in (None, "USD") for r in records):
            require(len(records) == 1 and observed == total)
    events, releases = [], {}
    for row in sorted(records, key=lambda r: r["id"]):
        source = prefix if len(records) == 1 else "cash-" + row["id"]
        events.append(v3_actions.Dividend(security_id=asset["sid"], source=source, per_share=row["rate"]))
        releases[source] = row["payable_date"]
    return events, releases


def _delay(day, row, precise):
    payable = session_input(row["payable_date"]) if row.get("payable_date") else day
    require(day <= payable <= day + timedelta(days=366))
    # Legacy captures booked at the preceding close. New schedules wait through
    # the payable close. A missing schedule is carried separately until supplied.
    calendar = closing_calendar(day)
    opening = calendar.date_to_session(payable, direction="next")
    if precise:
        return len(calendar.sessions_in_range(day, opening)) - 1 if row.get("payable_date") else 1
    return max(0, len(calendar.sessions_in_range(day, opening)) - 2)


def _separate(record, source, recipient):
    a, b = (record.get(source + key) for key in ("_symbol", "_cusip"))
    x, y = (record.get(recipient + key) for key in ("_symbol", "_cusip"))
    require(a and x and a != x and b != y and rc1_evidence.valid_cusip(b) and rc1_evidence.valid_cusip(y))


def merger(day, kind, record):
    require(kind in rc1_actions.MERGERS and rc1_action_index._event(kind, record).session == day
            and record.get("currency") in (None, "USD") and record.get("acquiree_symbol")
            and rc1_evidence.valid_cusip(record.get("acquiree_cusip")))
    fields = {"id", "effective_date", "ex_date", "process_date", "payable_date", "currency",
              "acquiree_symbol", "acquiree_cusip", "acquirer_symbol", "acquirer_cusip"}
    if kind == "cash_mergers":
        require(record.keys() <= fields | {"rate"})
        _positive(record.get("rate"))
        if record.get("acquirer_symbol") or record.get("acquirer_cusip"):
            _separate(record, "acquiree", "acquirer")
        return None
    _separate(record, "acquiree", "acquirer")
    if kind == "stock_and_cash_mergers":
        _positive(record.get("cash_rate"))
        fields.add("cash_rate")
    require(record.keys() <= fields | {"acquirer_rate", "acquiree_rate"})
    return rc1_event_terms._ratio(record.get("acquirer_rate"), record.get("acquiree_rate"))


def deal(asset, day, kind, record, target=None, opening=None, *, corroborated=False, precise=False):
    """The caller proves disappearance and the absence of competing events separately."""
    ratio = merger(day, kind, record)
    _party(asset, record, "acquiree")
    # An undated cash leg can omit a separate conditional payment. A processing date is not evidence.
    require(kind == "stock_mergers" or record.get("payable_date")
            or (kind == "cash_mergers" and corroborated is True))
    delay = _delay(day, record, precise)
    if ratio is None:
        require(target is None and opening is None)
        return v3_actions.CashDeal(security_id=asset["sid"], cash_per_share=record["rate"], delay=delay)
    require(target and target["sid"] != asset["sid"] and not target["issuer"].startswith("UNRESOLVED:"))
    _party(target, record, "acquirer")
    return v3_actions.Conversion(security_id=asset["sid"], delivered=target["sid"], issuer_id=target["issuer"],
                                 source_scale=Decimal(str(asset["scale"])), ratio=ratio,
                                 residual_price=_positive(opening), cash_per_share=record.get("cash_rate"),
                                 delay=delay)


def split(day, kind, record):
    """A fractional forward price adjustment alone can also represent a distribution."""
    if kind == "forward_splits":
        new, old = _positive(record.get("new_rate")), _positive(record.get("old_rate"))
        if new % old:
            record_date = session_input(record.get("record_date"))
            require(record_date <= day and record_date <= session_input(record.get("payable_date")))


def split_terms(day, kind, record):
    """Canonical Max split terms for daily books and PAPER. Validate the two rates before division."""
    require(kind in ("forward_splits", "reverse_splits") and record.get("ex_date") == str(day)
            and record.get("effective_date") in (None, str(day))
            and record.get("symbol") and record.get("new_symbol", record["symbol"]) == record["symbol"]
            and record.keys() <= {"id", "symbol", "new_symbol", "ex_date", "effective_date", "old_cusip",
                                  "cusip", "new_cusip", "payable_date", "process_date", "record_date",
                                  "old_rate", "new_rate", "due_bill_redemption_date"})

    def units(field):
        raw = record.get(field)
        value = _positive(Decimal(raw) if type(raw) is int else raw)
        require(value < 10 ** 11 and value.as_tuple().exponent >= -9)
        return Fraction(value)

    ratio = units("new_rate") / units("old_rate")
    require(ratio != 1 and (ratio < 1) == (kind == "reverse_splits"))
    for key in ("record_date", "payable_date", "due_bill_redemption_date"):
        if record.get(key) is not None:
            session_input(record[key])
    if ratio > 1 and ratio.denominator != 1:
        record_date = session_input(record.get("record_date"))
        require(record_date <= day and record_date <= session_input(record.get("payable_date")))
    return ratio


def parent(asset, day, record):
    """Price-only continuation never proves a child delivery."""
    require(rc1_action_index._event("spin_offs", record).session == day
            and record.keys() <= {"id", "ex_date", "record_date", "effective_date", "process_date", "payable_date",
                                  "new_symbol", "source_symbol", "new_cusip", "source_cusip", "new_rate", "source_rate"})
    _party(asset, record, "source")
    require(record.get("new_symbol") and rc1_evidence.valid_cusip(record.get("new_cusip"))
            and session_input(record["record_date"]) <= day <= session_input(record["payable_date"]))
    return rc1_event_terms._ratio(record.get("new_rate"), record.get("source_rate"))


def spin(asset, day, record, target, opening):
    ratio = parent(asset, day, record)
    _separate(record, "source", "new")
    _party(target, record, "new")
    require(asset["sid"] != target["sid"] and session_input(record["payable_date"]) == day)
    return v3_actions.Spin(security_id=asset["sid"], child=target["sid"], ratio=ratio,
                           residual_price=_positive(opening))
