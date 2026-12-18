"""Private HTML section for the RC1 PAPER journal page."""

from decimal import Decimal
from html import escape

from .rc1_alignment_values import VIEWS


def _number(value, places=2):
    if value is None:
        return "Unknown"
    return f"{Decimal(value):,.{places}f}"


def _row(values):
    return "<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in values) + "</tr>"


def _scope(item):
    if item.get("recover_from"):
        return f"Recovery from {item['recover_from']}"
    if item.get("reduce_only"):
        return "Supervised reduction"
    return "—" if item["status"] == "unknown" else "Opening"


def _positions(item):
    rows = []
    for row in [item["stocks"], *item["positions"]]:
        name = "Cash" if row["kind"] == "cash" else row["symbol"]
        values = [_number(row["usd"][v]) + " · " + _number(row["percent"][v], 3) + "%" for v in VIEWS]
        rows.append(_row([name, *values, _number(row["gap_usd"]), _number(row["gap_pp"], 4),
                          row.get("reason") or "—"]))
    return f"""<h2>{item['session']} · {escape(_scope(item))} values in USD</h2>
        <p>Controller mandate {_number(item['controller_percent'])}% Core · Opening marks from
        {escape(item['price_source'])} · Intended funding shortfall {_number(item['shortfall_usd']['intended'])} USD</p>
        <table><thead><tr><th>Holding</th><th>Intended</th><th>Permitted</th><th>Achieved</th>
        <th>Gap USD</th><th>Gap pp</th><th>Reason</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"""


def section(result):
    if result["status"] == "blocked":
        return "<section><h2>Opening alignment unavailable</h2><p>Check both journal snapshots.</p></section>"
    rows = []
    for item in result["sessions"]:
        if item["status"] == "unknown":
            rows.append(_row([item["session"], _scope(item), "Unknown", item["reason"], "—", "—", "—"]))
        else:
            rows.append(_row([item["session"], _scope(item), item["status"].title(), _number(item["stocks"]["gap_pp"], 4),
                              item["gap_sessions"], item["sessions_to_alignment"] or "—",
                              _number(item["wealth_gap_usd"])]))
    last = result["sessions"][-1]
    detail = _positions(last) if last["status"] != "unknown" else "<p>Latest opening unmeasured.</p>"
    return f"""<section><h2>Opening alignment · {result['unmeasured']} unmeasured</h2>
        <p>Verified journal outcomes valued at each reference open. Gaps show achieved minus intended.
        Stock exposure excludes BIL and cash. A difference does not authorize an order.</p>
        <table><thead><tr><th>Session</th><th>Scope</th><th>Status</th><th>Stock gap pp</th><th>Sessions in gap</th>
        <th>Sessions to alignment</th><th>Wealth gap USD</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
        </section><section>{detail}</section>"""
