"""Prepare or replay a private RC1 origin. Never install a panel or start a book."""

import argparse
from datetime import date, datetime, timedelta, timezone
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
from time import sleep
import zlib

import psycopg

from . import alpaca_data, alpaca_paper, figi, postgres, rc1_actions, rc1_collect, rc1_history
from . import rc1_evidence as ev, rc1_prices, rc1_reference, sentinel_checkpoints
from .paper_price_refresh import publish_bytes
from .planning import PlanningRefused, closing_calendar
from .ranking import MINIMUM_LEADERS


class Source(alpaca_data.MarketData):
    def _get_json(self, origin, path, params):
        sleep(0.32)
        return super()._get_json(origin, path, params)


def now():
    return datetime.now(timezone.utc)


def _snapshot(dsn, day, calendar, original=None, intervals=None):
    with psycopg.connect(dsn) as db:
        sentinel_checkpoints.lock_offline(db)
        if rc1_collect.latest(db) or not postgres.planning_journal_empty(db):
            raise ev.invalid()
        catalog, eligible = rc1_collect.inventory(db, day)
        if original is None:
            return catalog, {v.asset.ticker: v.asset for v in eligible.values()}
        if original != catalog:
            raise ev.invalid()
        _, verified, observations = rc1_collect.interval_claims(day, intervals)
        _, short = rc1_collect.coverage(db, day, calendar, eligible, catalog, verified, observations)
        if len(eligible) - len(short) < MINIMUM_LEADERS:
            raise PlanningRefused("RC1_LISTING_HISTORY_REQUIRED", "Insufficient dated coverage")
        return len(short)


def _match(client, catalog):
    if client is not None:
        rows = client.request("/v2/assets?status=active&asset_class=us_equity")
        if {a.asset_id: a for a in figi.inventory(rows)} != {k: v.asset for k, v in catalog.entries.items()}:
            raise ev.invalid()


def _intervals(day, assets, dates, reader):
    if not dates:
        raise PlanningRefused("RC1_LISTING_HISTORY_REQUIRED", "Missing dated coverage")
    listings = {assets[s].asset_id: dict(asset=assets[s], first=str(d)) for s, d in dates.items()}
    return rc1_collect.Intervals(session=str(day), reference="online-v1:" + reader.digest.hexdigest(),
                                 listings=listings)


def _same_day(day, online):
    if online and now().astimezone(alpaca_data.MARKET_ZONE).date() != day:
        raise ev.invalid()


def _capture(dsn, root, day, source, client):
    online = source is not None
    _same_day(day, online)
    calendar = closing_calendar(day)
    if not calendar.is_session(day):
        raise ev.invalid()
    end = calendar.session_close(day).to_pydatetime() + timedelta(minutes=5)
    if now() < end + alpaca_data.SIP_DELAY:
        raise PlanningRefused("ALPACA_CLOSE_NOT_READY", "Wait for delayed close prints")
    days = tuple(calendar.sessions_window(day, -300).date)
    catalog, assets = _snapshot(dsn, day, calendar)
    if online:
        client.account()
    _match(client, catalog)
    reader = rc1_reference.Reader(root, day, source, client)
    actions = rc1_actions.capture(root, source, days[0], day)
    index = rc1_history.action_index(actions.groups)
    reader.digest.update(bytes.fromhex(rc1_actions.fingerprint("groups", actions.groups)))
    dates = rc1_reference.identities(reader, calendar, days, assets, actions.groups)
    confirmed = rc1_reference.confirmed(reader, days, assets, dates, end)
    _snapshot(dsn, day, calendar, catalog, _intervals(day, assets, confirmed, reader))
    _same_day(day, online)
    prices = rc1_prices.capture(root, source, day, set(assets), now(), initial=True)
    qualified = {s: d for s, d in confirmed.items() if ev.continuous(assets[s], d, prices, index)}
    del prices
    _match(client, catalog)
    intervals = _intervals(day, assets, qualified, reader)
    short = _snapshot(dsn, day, calendar, catalog, intervals)
    _same_day(day, online)
    path = root / "online-intervals.json"
    data = postgres.canonical_json(intervals.model_dump(mode="json"))
    if path.exists():
        if path.read_bytes() != data:
            raise ev.invalid()
    elif online:
        publish_bytes(path, data)
    else:
        raise ev.invalid()
    return dict(status="prepared" if online else "verified", session=str(day), eligible=len(assets),
                identified=len(dates), confirmed=len(confirmed), qualified=len(qualified),
                covered=len(assets) - short, short=short)


def prepare(dsn, root, day, source=None, client=None):
    if (not dsn or (source is None) != (client is None) or not root.is_absolute()
            or root.resolve() != root):
        raise ev.invalid()
    if source is not None:
        root.mkdir(mode=0o700, exist_ok=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ev.invalid()
    directory = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flock(directory, LOCK_EX | LOCK_NB)
        if any(p.is_symlink() or not p.is_file() or p.stat().st_uid != os.getuid() for p in root.iterdir()):
            raise ev.invalid()
        marker = root / ".online-session"
        if source is not None and not any(root.iterdir()):
            publish_bytes(marker, str(day).encode())
        if not marker.is_file() or marker.read_bytes() != str(day).encode():
            raise ev.invalid()
        return _capture(dsn, root, day, source, client)
    finally:
        os.close(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=date.fromisoformat)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        inputs = () if args.verify else (Source(), alpaca_paper.client_from_environment())
        result = prepare(os.getenv("STOCKER_PLANNING_DSN"), args.directory, args.session, *inputs)
    except PlanningRefused as error:
        result = dict(status="blocked", reason=error.reason)
    except (alpaca_paper.PaperReadBlocked, psycopg.Error, ValueError, OSError, EOFError,
            zlib.error, KeyError, TypeError, AttributeError):
        result = dict(status="blocked", reason="RC1_ONLINE_INVALID")
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(int(result["status"] == "blocked"))
