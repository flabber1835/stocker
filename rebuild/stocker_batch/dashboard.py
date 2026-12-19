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
    legs = [[r["symbol"], "Exit", r["exit_reason"], r["slot"]] for r in exits]
    legs.extend([r["symbol"], "Entry", _money(r["intended"]), r["slot"]] for r in entries)
    lots = [[r["symbol"], r["slot"], r["shares"], _money(r["close"]), r["age"],
             r["exit_reason"] or "Hold"] for r in holdings]
    measures = _rows([_pct(obs[k]) for k in ("damaged_breadth", "green_breadth", "recent_r20", "spy_r20")]
                     + [int(obs["stops20"])],
                     ["Damaged holdings", "Green holdings", "Leaders · 20 sessions", "SPY · 20 sessions",
                      "Stop exits · 20 sessions"])
    return f"""
    <header><div><small>Upcoming open · {date.fromisoformat(data['opening']):%d %b %Y}</small>
    <h1>Next session</h1></div><div class="tag">Simulation only</div></header>
    <div class="metrics">
      <section><small>Shadow NAV</small><strong>{_money(data['shadow_nav'])}</strong>
        <footer>Cash {_money(data['shadow_cash'])}</footer></section>
      <section><small>Simulator equity</small><strong>{_money(data['simulator_equity'])}</strong>
        <footer>No broker balance</footer></section>
      <section><small>Core exposure</small><strong>{exposure:.0%}</strong>
        <footer>Previous {_pct(data['previous'])} · BIL {1-exposure:.0%}</footer></section>
      <section><small>Shadow positions</small><strong>{len(holdings)} / 20</strong>
        <footer>{len(entries)} {"entry" if len(entries) == 1 else "entries"} ·
        {len(exits)} {"exit" if len(exits) == 1 else "exits"}</footer></section>
    </div><div class="grid">
    <section><small>Wealth Core V3</small><h2>Shadow performance</h2>
    {_curve(data['nav_history'])}
    <footer>Drawdown {_pct(obs['shadow_drawdown'])} · 20-session return {_pct(obs['shadow_r20'])}</footer></section>
    <section><small>Sentinel RC1</small><h2>{controls}</h2>{measures}</section></div>
    <section><small>Strategy instructions · {int(data['deferred'])} deferred</small>
    <h2>Planned changes</h2>
    {_table(["Ticker","Action","Reason or budget","Slot"],legs,"No pending changes to the shadow holdings.")}
    <footer>Shadow budgets precede account sizing. Exposure changes may require additional trades.</footer></section>
    <section><small>Underlying portfolio</small><h2>Holdings at close</h2>
    {_table(["Ticker","Slot","Shares","Raw close","Age","Plan"],lots,"No shadow positions at this close.")}</section>
    <section><small>Evidence · read only</small><h2>Published close</h2>
    <p>Inputs <code>{escape(data['capture'])}</code></p><p>Plan <code>{escape(data['plan_digest'])}</code></p>
    <footer>This snapshot does not track subsequent orders, service health or PAPER execution.</footer></section>"""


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
    <title>Caesar’s Palace · RC1 shadow · {session}</title><style>{style}</style></head>
    <body><nav><b>Caesar’s Palace</b><span>RC1 / SHADOW</span><time>Close · {session:%d %b %Y}</time></nav>
    <main>{body}</main></body></html>""", valid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    html, ok = render(parser.parse_args().session, sys.stdin.read())
    sys.stdout.buffer.write(html.encode("utf-8"))
    raise SystemExit(0 if ok else 1)
