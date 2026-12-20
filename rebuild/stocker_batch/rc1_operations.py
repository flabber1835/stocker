"""Render a private, read-only report of the dedicated PAPER opening journal."""

import argparse
from datetime import date, datetime, timezone
from decimal import Decimal
from html import escape
import os
import sys

import psycopg

from . import execution as journal, paper_coordination, postgres, rc1_approval, rc1_funding, rc1_posted
from .alpaca_paper import PaperReadBlocked
from .paper_orders import valid_paper_symbol
from .planning import decimal_text


def _amount(value):
    if value is None:
        return "—"
    amount = Decimal(value)
    if not amount.is_finite() or amount < 0 or amount.adjusted() > 40 or amount.as_tuple().exponent < -40:
        raise ValueError("Invalid recorded quantity")
    return decimal_text(amount)


def _checks(db, day):
    approval = db.execute(f"""
        SELECT a.account_id, a.approval_id, a.rc1_verified_at IS NOT NULL, a.rc1_review IS NOT NULL
        FROM {postgres.TABLE} p JOIN {paper_coordination.APPROVALS} a ON a.plan_request_id=p.request_id
        WHERE p.target_session=%s AND p.frozen_input->>'funding'=%s
    """, (day, rc1_posted.POLICY)).fetchone()
    if approval:
        try:
            account, key, verified, reviewed = approval
            selected = rc1_approval.load(db, account, day, key)
            if reviewed:
                from . import rc1_resolution
                rc1_resolution.closing(db, selected, key)
            complete = verified and not reviewed
            legs = {leg["symbol"]: leg for leg in selected.saved["proposal"]["legs"]}
            rows = db.execute(f"SELECT security_id, result FROM {journal.INTENTS} WHERE plan_request_id=%s",
                              (selected.saved["request_id"],)).fetchall()
            receipts = dict(rows)
            applied = rc1_funding.applied(db, selected, key, legs, receipts, opening=complete)
            if len(rows) != len(receipts) or complete and set(rc1_posted.sequence(selected, applied)) != receipts.keys():
                return ["UNKNOWN"]
            buys = selected.plan.buys
            if all("approved_notional" in applied[name] for name in buys):
                count = sum(applied[name]["notional"] != "0" for name in buys)
                return [f"FUNDING · {count} of {len(buys)} purchases funded"]
        except (PaperReadBlocked, paper_coordination.CoordinationUnavailable, ValueError, TypeError, KeyError,
                AttributeError, ArithmeticError):
            return ["UNKNOWN"]
    return [s.upper() if s in ("reconciled", "no_trade", "blocked") else "UNKNOWN"
            for s, in db.execute(f"SELECT result->>'status' FROM {journal.PREFLIGHT} WHERE target_session=%s", (day,))]


def _read(db, day):
    db.read_only = True
    db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    initialized, simulation, bound = db.execute(f"""
        SELECT {journal.PAPER_INITIALIZED_SQL}, {journal.SIMULATOR_SQL}, EXISTS(SELECT 1 FROM {journal.PAPER_ACCOUNT})
    """).fetchone()
    if not initialized or simulation or not paper_coordination.dedicated(db):
        raise ValueError("Wrong journal")
    rows = db.execute(f"""
        SELECT security_id, result->>'target_session',
               CASE WHEN {rc1_approval.REVIEWED_UNSENT} THEN 'reviewed unsent'
                    WHEN {rc1_approval.REVIEWED_TERMINAL} THEN 'reviewed terminal' ELSE result->>'status' END,
               shares, notional, result->>'filled_shares', result->>'fill_price'
        FROM {journal.INTENTS} i
        WHERE result->>'target_session' = %s OR result->>'target_session' IS NULL
           OR (coalesce(result->>'status', '') != 'reconciled' AND NOT ({rc1_approval.REVIEWED_UNSENT})
               AND NOT ({rc1_approval.REVIEWED_TERMINAL}))
        ORDER BY result->>'target_session', security_id, client_order_id
    """, (str(day),))
    lines = []
    unknown = blocked = 0
    for ticker, session, status, shares, notional, filled, price in rows:
        if status not in ("reconciled", "partial", "blocked", "reviewed unsent", "reviewed terminal") or session is None:
            status = "unknown"
        unknown += status == "unknown"
        blocked += status in ("blocked", "partial")
        symbol = ticker if valid_paper_symbol(ticker) else "Unverified"
        size = f"${_amount(notional)}" if notional is not None else f"{_amount(shares)} shares"
        cells = [str(date.fromisoformat(session)) if session else "Missing", symbol, status.upper(),
                 size, _amount(filled), _amount(price)]
        lines.append("<tr>" + "".join(f"<td>{escape(value)}</td>" for value in cells) + "</tr>")
    preflight = _checks(db, day)
    pending = rc1_approval.pending(db)
    review = bool(pending or unknown or blocked or set(preflight) & {"UNKNOWN", "BLOCKED"} or (lines and not bound))
    heading = "Review required" if review else "Journal snapshot"
    banner = ("Verify each UNKNOWN by its original client order ID before any retry."
              if unknown else "This report cannot confirm the current broker state.")
    table = ("<table><thead><tr><th>Session</th><th>Symbol</th><th>Status</th><th>Requested</th>"
             "<th>Filled shares</th><th>Fill price</th></tr></thead><tbody>" + "".join(lines) + "</tbody></table>"
             if lines else "<p>No matching order records.</p>")
    return f"""<h1>{heading}</h1><p>{banner}</p><section>
        <h2>Unknown orders across the journal · {unknown}</h2>
        <p>Pending account verification · {', '.join(map(str, pending)) or 'None'}</p>
        <p>Account binding · {'Present' if bound else 'Absent'}</p>
        <p>Opening checks · {', '.join(sorted(preflight)) or 'None recorded'}</p></section>
        <section><h2>Orders and unresolved outcomes</h2>{table}</section>""", not review


def render(dsn, day: date, *, alignment_from=None, planning_dsn=None):
    observed = datetime.now(timezone.utc).strftime("%d %b %Y · %H:%M UTC")
    try:
        if not dsn or not dsn.strip():
            raise ValueError("No PAPER journal")
        with psycopg.connect(dsn, connect_timeout=5) as db:
            body, ok = _read(db, day)
            if alignment_from is not None:
                from . import rc1_alignment, rc1_alignment_page

                result = rc1_alignment.read(db, planning_dsn, alignment_from, day)
                body += rc1_alignment_page.section(result)
                ok = ok and result["status"] == "measured"
    except (ValueError, TypeError, ArithmeticError, psycopg.Error):
        body, ok = "<h1>Journal unavailable</h1><p>Check the dedicated PAPER connection and receipts.</p>", False
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
    <title>Stocker · PAPER · {day}</title><style>
    body{{margin:0;background:#f2f5f3;color:#172f33;font:16px/1.5 system-ui,sans-serif}}
    nav{{background:#122d30;color:white;padding:18px 5%}}main{{max-width:1100px;width:90%;margin:32px auto}}
    section{{background:white;border:1px solid #dce4df;border-radius:12px;padding:20px;margin:20px 0;overflow:auto}}
    h1{{color:{'#104941' if ok else '#9c4306'}}}h2{{font-size:20px;margin:0 0 12px}}
    table{{width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse;text-align:left}}
    th,td{{white-space:nowrap;padding:10px;border-bottom:1px solid #e1eae5}}footer,th{{color:#52666a}}
    </style></head><body><nav><b>Stocker</b> · PAPER journal · {day}</nav>
    <main>{body}<footer>Read only · {observed} · No broker connection</footer></main></body></html>""", ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    parser.add_argument("--alignment-from", type=date.fromisoformat,
                        help="Include verified opening alignment from this session through the requested date")
    args = parser.parse_args()
    page, ok = render(os.getenv("STOCKER_PAPER_DSN"), args.session, alignment_from=args.alignment_from,
                      planning_dsn=os.getenv("STOCKER_PLANNING_DSN"))
    sys.stdout.buffer.write(page.encode("utf-8"))
    raise SystemExit(int(not ok))
