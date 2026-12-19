"""Render a dated RC1 shadow snapshot as a local, script-free page."""

import argparse
from datetime import date
from decimal import Decimal
from html import escape
import json
from pathlib import Path
import sys


def _amount(value):
    if isinstance(value, bool):
        raise ValueError("Invalid amount")
    amount = Decimal(str(value))
    if not amount.is_finite() or abs(amount) > Decimal("1e30"):
        raise ValueError("Invalid amount")
    return amount


def _money(value):
    return f"${_amount(value):,.2f}"


def _pct(value):
    return "—" if value is None else f"{_amount(value):.1%}"


def _curve(values):
    if not isinstance(values, list) or not values:
        raise ValueError("Empty history")
    values = [float(_amount(v)) for v in values]
    if len(values) < 2:
        return '<p class="empty">First mark recorded. The chart starts at the next close.</p>'
    lo, hi = min(values), max(values)
    points = " ".join(f"{i * 480 / (len(values)-1):.2f},{8 + 84 * (hi-v) / (hi-lo) if hi>lo else 50:.2f}"
                      for i, v in enumerate(values))
    return f"""<svg viewBox="0 0 480 102" role="img" aria-label="Shadow NAV from
        {_money(values[0])} to {_money(values[-1])}">
        <path d="M0 8H480M0 50H480M0 92H480" stroke="var(--rule)" fill="none"/>
        <polygon points="0,101 {points} 480,101" fill="currentColor" opacity=".12"/>
        <polyline points="{points}" stroke="currentColor" stroke-width="3" fill="none"/></svg>
        <footer>{len(values)} closes · {_money(lo)} low · {_money(hi)} high</footer>"""


def _rows(records, labels):
    return "".join(f"<div class='stat'><span>{label}</span><b>{value}</b></div>"
                   for label, value in zip(labels, records, strict=True))


def _table(headers, rows, empty):
    if not rows:
        return f"<p class='empty'>{empty}</p>"
    head = "".join(f"<th>{title}</th>" for title in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(x))}</td>" for x in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _slot(index):
    if type(index) is not int or not 0 <= index < 20:
        raise ValueError("Invalid slot")
    return f"{index + 1:02d}"


def _body(data):
    obs = data["observation"]
    flags = {"fast": "Fast defense", "slow": "Slow defense", "recovering": "Recovery wait",
             "owned": "Portfolio impairment", "divergence": "Leadership divergence"}
    controls = " · ".join(label for k, label in flags.items() if data["controls"][k]) or "Full participation"
    exposure = float(_amount(data["exposure"]))
    if exposure not in (0., .55, 1.) or float(data["bills"]) != round(1-exposure, 2):
        raise ValueError("Invalid allocation")
    entries = data["entries"]
    holdings = data["holdings"]
    exits = [r for r in holdings if r["exit_reason"]]
    legs = [[r["symbol"], "Exit", r["exit_reason"], _slot(r["slot"])] for r in exits]
    legs.extend([r["symbol"], "Entry", _money(r["intended"]), _slot(r["slot"])] for r in entries)
    lots = [[r["symbol"], _slot(r["slot"]), r["shares"], _money(r["close"]), r["age"],
             r["exit_reason"] or "Hold"] for r in holdings]
    measures = _rows([_pct(obs[k]) for k in ("damaged_breadth", "green_breadth", "recent_r20", "spy_r20")]
                     + [int(obs["stops20"])],
                     ["Damaged holdings", "Green holdings", "Leaders · 20 sessions", "SPY · 20 sessions",
                      "Stop exits · 20 sessions"])
    return f"""
    <header><h1>Plan · {date.fromisoformat(data['opening']):%d %b %Y}</h1>
    <div class="tag">Simulation only</div></header>
    <div class="metrics">
      <section><small>Wealth Core</small><strong>{_money(data['shadow_nav'])}</strong>
        <footer>Cash {_money(data['shadow_cash'])}</footer></section>
      <section><small>Simulated equity</small><strong>{_money(data['simulator_equity'])}</strong></section>
      <section><small>Target exposure</small><strong>{exposure:.0%}</strong>
        <footer>Previous {_pct(data['previous'])} · BIL {1-exposure:.0%}</footer></section>
      <section><small>Positions</small><strong>{len(holdings)} / 20</strong>
        <footer>{len(entries)} {"entry" if len(entries) == 1 else "entries"} ·
        {len(exits)} {"exit" if len(exits) == 1 else "exits"}</footer></section>
    </div><div class="grid">
    <section><h2>Wealth Core performance</h2>
    {_curve(data['nav_history'])}
    <footer>Drawdown {_pct(obs['shadow_drawdown'])} · 20-session return {_pct(obs['shadow_r20'])}</footer></section>
    <section><small>Sentinel</small><h2>{controls}</h2>{measures}</section></div>
    <section><small>{int(data['deferred'])} deferred</small>
    <h2>Planned changes</h2>
    {_table(["Ticker","Action","Reason or budget","Slot"],legs,"No entries or exits")}
    <footer>Amounts before exposure adjustment</footer></section>
    <section><h2>Wealth Core holdings</h2>
    {_table(["Ticker","Slot","Shares","Raw close","Age","Plan"],lots,"No positions")}</section>
    <details><summary>Close records</summary>
    <p>Inputs <code>{escape(data['capture'])}</code></p><p>Plan <code>{escape(data['plan_digest'])}</code></p>
    </details>"""


def render(session: date, source: str) -> tuple[str, bool]:
    style = Path(__file__).with_name("dashboard.css").read_text(encoding="utf-8")
    valid = False
    reason = "Missing or invalid snapshot"
    try:
        snapshot = json.loads(source)
        if snapshot["session"] != str(session) or snapshot["mode"] != "shadow":
            reason = "Wrong session or journal"
        elif snapshot["status"] == "observed":
            if date.fromisoformat(snapshot["opening"]) <= session:
                raise ValueError("Wrong opening")
            body = _body(snapshot)
            valid = True
        elif snapshot["status"] == "blocked":
            reason = escape(str(snapshot["reason"]))
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError):
        pass
    if not valid:
        body = f"<section><small>Blocked</small><h1>Snapshot unavailable</h1><p>{reason}</p></section>"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <title>Caesar’s Palace · Simulation · {session}</title><style>{style}</style></head>
    <body><nav><b>Caesar’s Palace</b><time>As of {session:%d %b %Y}</time></nav>
    <main>{body}</main></body></html>""", valid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    html, ok = render(parser.parse_args().session, sys.stdin.read())
    sys.stdout.buffer.write(html.encode("utf-8"))
    raise SystemExit(0 if ok else 1)
