"""One-way export of dated, unscaled Wealth Core research features, run via python -IB -."""

from datetime import UTC, datetime, timedelta
import gzip
from hashlib import sha256
from itertools import combinations, pairwise
import json
import math
import re
import statistics
import sys


# Keep controller outputs, broker records and account identifiers out of the query.
# A single statement sees the same publication, measurement and panel snapshot.
QUERY = """
SELECT r.initial, r.evidence, r.digest, r.payload,
       c.result #> '{plan,shadow_book,holdings}', c.result #> '{plan,shadow_book,entries}',
       c.result #> '{plan,action_tickers}', c.result #>> '{plan,shadow_nav}',
       convert_from(j.payload, 'UTF8')::jsonb -> 'observation'
FROM stocker_rebuild.rc1_publication p
JOIN stocker_rebuild.rc1_panel r ON r.session=p.session AND r.digest=p.capture
JOIN stocker_rebuild.close_runs c ON c.request_id=p.request_id
JOIN stocker_rebuild.sentinel_checkpoints j ON j.session=p.session
    AND j.checkpoint_id=c.result #>> '{plan,sentinel_checkpoint_id}'
WHERE p.session=%s AND c.target_session=%s
    AND c.result->>'status'='projected' AND c.result->>'plan_digest'=p.plan_digest
    AND c.result #>> '{plan,close_session}'=to_char(p.session,'YYYY-MM-DD')
    AND c.result #>> '{plan,shadow_book,session}'=to_char(p.session,'YYYY-MM-DD')
    AND c.result #>> '{plan,target_session}'=to_char(c.target_session,'YYYY-MM-DD')
    AND NOT EXISTS (SELECT 1 FROM stocker_rebuild.rc1_publication WHERE session>p.session)
"""


def read_close(socket, day, opening):
    import psycopg

    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", socket):
        raise ValueError("local planning socket required")
    with psycopg.connect(host=socket, user="rc1_shadow", dbname="planning", connect_timeout=5,
                         options="-c default_transaction_read_only=on -c statement_timeout=10000 "
                                 "-c lock_timeout=750") as db:
        if db.execute("SHOW transaction_read_only").fetchone() != ("on",):
            raise ValueError("read-only transaction required")
        return db.execute(QUERY, (day, opening)).fetchone()


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("invalid positive measurement")
    return value


def pct(value):
    return None if value is None else round(float(value) * 100, 3)


def returns(prices):
    return {f"return_{n}d_pct": pct(prices[-1] / prices[-n-1] - 1)
            if all(prices[-n-1:]) else None for n in (5, 20, 60)}


def positions(held, pending, tickers, nav, series, dates):
    stable = {}
    for key, listing in series.items():
        sid = listing.get("permanent_id") or key
        if sid in stable:
            raise ValueError("ambiguous listing")
        stable[sid] = listing

    holdings, entries, changes, following = [], [], {}, {}
    for lots, output in ((held, holdings), (pending, entries)):
        for lot in lots:
            sid = lot["security_id"]
            symbol, listing = tickers[sid], stable[sid]
            if not re.fullmatch(r"[A-Z][A-Z0-9.]{0,14}", symbol) or listing["asset"]["ticker"] != symbol:
                raise ValueError("listing mismatch")
            bars = listing["bars"][-61:]
            prices = []
            for day, bar in zip(dates, bars, strict=True):
                if bar is not None and bar["session"] != day:
                    raise ValueError("misaligned history")
                signal = bar["signal_close"] if bar else None
                prices.append(None if signal is None else positive(signal))
            if prices[-1] is None:
                raise ValueError("missing closing mark")
            row = dict(ticker=symbol, **returns(prices))
            if output is holdings:
                weight = positive(lot["shares"]) * positive(bars[-1]["raw_close"]) / nav
                row.update(weight_pct=pct(weight), exit=lot.get("exit_reason") is not None)
            else:
                row.update(intended_weight_pct=pct(positive(lot["intended"]) / nav))
            if all(prices):
                daily = [b / a - 1 for a, b in pairwise(prices)]
                if max(daily) != min(daily):
                    if output is holdings:
                        changes[symbol] = daily
                    if not row.get("exit"):
                        following[symbol] = daily
            output.append(row)
    return dict(holdings=holdings, entries=entries, correlations_60d=strongest(changes),
                planned_correlations_60d=strongest(following))


def strongest(changes):
    pairs = [(statistics.correlation(changes[a], changes[b]), a, b)
             for a, b in combinations(sorted(changes), 2)]
    return [dict(pair=[a, b], r=round(r, 4)) for r, a, b in sorted(pairs, reverse=True)[:5]]


def snapshot(row, dates):
    initial, evidence, digest, data, held, pending, tickers, mark, obs = row
    day = dates[-1]
    check = sha256(f"{day}|{initial}|{evidence}".encode())
    check.update(data)
    nav = positive(mark)
    if check.digest() != bytes(digest) or obs["session"] != day or positive(obs["shadow_nav"]) != nav:
        raise ValueError("inconsistent observation")
    panel = json.loads(gzip.decompress(data))
    if len(dates) != 61 or sorted(panel["spy"])[-61:] != dates:
        raise ValueError("inconsistent reference history")
    spy = [positive(panel["spy"][d]) for d in dates]
    index = returns(spy)
    index["daily_volatility_20d_pct"] = pct(statistics.stdev(b / a - 1 for a, b in pairwise(spy[-21:])))
    core = {f"return_{n}d_pct": pct(obs[f"shadow_r{n}"]) for n in (5, 10, 20, 40)}
    core.update(drawdown_pct=pct(obs["shadow_drawdown"]), damaged_pct=pct(obs["damaged_breadth"]),
                green_pct=pct(obs["green_breadth"]), stops_20d=int(obs["stops20"]))
    leaders = {f"return_{n}d_pct": pct(obs[f"recent_r{n}"]) for n in (20, 40)}
    return dict(wealth_core=core, leaders=leaders, spy=index,
                **positions(held, pending, tickers, nav, panel["series"], dates))


def collect(now, calendar, fetch):
    now = now.astimezone(UTC)
    session = calendar.date_to_session(now.date(), direction="previous")
    if now < calendar.session_close(session):
        session = calendar.previous_session(session)
    following = calendar.next_session(session)
    close, opening = calendar.session_close(session), calendar.session_open(following)
    recent = [str(d.date()) for d in calendar.sessions_window(session, -65)[-65:]]
    if len(recent) != 65 or recent[-1] != str(session.date()):
        raise ValueError("incomplete calendar")
    result = dict(session=recent[-1], previous=recent[-2], recent_sessions=recent,
                  close_utc=close.isoformat(), open_utc=opening.isoformat(), snapshot=None)
    if close + timedelta(minutes=15) <= now < opening:
        row = fetch(session.date(), following.date())
        if row is not None:
            result["snapshot"] = snapshot(row, recent[-61:])
    return result


if __name__ == "__main__":
    from exchange_calendars import get_calendar

    xnys = get_calendar("XNYS", start="1997-01-01", end="2100-12-31")
    try:
        result = collect(datetime.now(UTC), xnys, lambda day, target: read_close(sys.argv[1], day, target))
        print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    except Exception:
        sys.exit("Research snapshot unavailable")
