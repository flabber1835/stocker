"""Private, scheduled PAPER observer. The web server never runs this module."""

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

if __package__:
    from . import broker_report, opening_report, paper_view, project
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import broker_report
    import opening_report
    import paper_view
    import project

BASE = Path("/home/stocker-testudo/testudo")
STATUS = BASE / "research/max-state/status.json"
FENCE = BASE / "max-switch.pending"
OUTPUT = BASE / "display/paper.json"
require = paper_view.require


def now():
    return datetime.now(timezone.utc)


def reserved(stamp):
    # Avoid even a delayed run competing for the daily lock during a preflight or close.
    clock = stamp.astimezone(paper_view.NY).strftime("%H:%M")
    hour, minute = map(int, clock.split(":"))
    if "09:35" <= clock < "09:42":
        # The extra observer slot never competes with an exchange-session opening.
        from exchange_calendars import get_calendar
        day = stamp.astimezone(paper_view.NY).date()
        return bool(get_calendar("XNYS", start=str(day - timedelta(days=14)),
                                 end=str(day + timedelta(days=14))).is_session(day))
    return ("09:15" <= clock < "09:57" or "10:00" <= clock < "10:15"
            or hour in (8, 17, 19, 21, 23) and 42 <= minute < 55
            or hour in (17, 19, 21, 23) and 17 <= minute < 37)


def client_for(broker, market, account):
    class Observer(broker.PaperClient):
        def _request(self, path, *, order, allow_missing):
            require(order is None and broker.PAPER_ORIGIN == "https://paper-api.alpaca.markets")
            require(re.fullmatch(r"/v2/(?:account|clock|positions|assets/[A-Za-z0-9._-]+|"
                                 r"orders(?:/[A-Za-z0-9:_-]+)?|account/activities(?:/FILL)?)"
                                 r"(?:\?[a-zA-Z0-9_.:=&%+,-]+)?", path))
            return super()._request(path, order=None, allow_missing=allow_missing)

    key, secret, expected = (market[name].strip() for name in broker.PAPER_BINDINGS)
    require(key and secret and UUID(expected) == account)
    return Observer(key, secret, account)


def verify_db(db, state):
    require(db.info.host == str(state / "socket") and 160000 <= db.info.server_version < 170000)
    require(db.execute("""
        SELECT current_database(), current_user, current_setting('transaction_read_only'),
               inet_server_addr() IS NULL, current_setting('listen_addresses')
    """).fetchone() == ("paper", "rc1_paper", "on", True, ""))


def plan(host, settings, db, client, revision, pin, status, *, strict):
    mandate, shadow = settings[:2]
    opening = status["next_open"]
    day = date.fromisoformat(opening)
    if now().astimezone(paper_view.NY).strftime("%Y-%m-%dT%H:%M") >= opening + "T09:30":
        return "past", []
    if paper_view.held(BASE) or os.path.lexists(STATUS.parent / "ATTENTION"):
        return "blocked", []

    def authorize(connection):
        require(not os.path.lexists(FENCE) and not reserved(now()))
        verify_db(connection, host.STATE)
        require(host._settings(revision, pin) == settings)
        host.source.current(close)
        host._window("preflight", day)
        return mandate

    try:
        scheduled = host._opening("preflight", mandate)
        if scheduled is None:
            # A closed calendar date has no worker. Rebuild the read-only preview
            # only for the adjacent opening bound to the published close.
            today = now().astimezone(paper_view.NY).date()
            prior = date.fromisoformat(status["session"])
            if not prior < today < day:
                return "pending", []
            calendar = host.closing_calendar(day)
            require(not calendar.is_session(today) and calendar.previous_session(day).date() == prior)
        elif scheduled != day:
            return "pending", []
        host._window("preflight", day)
        require(not reserved(now()))
        with host.source.locked(day, mandate.bill, continuation=day > mandate.first) as close:
            require(close.lineage == status["lineage"] and str(close.reading.session) == status["session"]
                    and close.reading.target == status["target"] and close.reading.next_open == day)
            os.environ["STOCKER_RC1_DIRECTORY"] = shadow["STOCKER_RC1_DIRECTORY"]
            try:
                orders = opening_report.preview(
                    db, client, mandate, authorize, close, shadow["STOCKER_PLANNING_DSN"])
                return ("blocked", []) if paper_view.held(BASE) else ("ready", orders)
            finally:
                os.environ.pop("STOCKER_RC1_DIRECTORY", None)
    except Exception:
        if strict:
            raise
        # A failed preview cannot erase independently verified holdings or promise an order.
        return "unavailable", []


def collect(revision, pin, app, *, strict=False):
    require(re.fullmatch("[0-9a-f]{40}", revision) and re.fullmatch("[0-9a-f]{64}", pin)
            and re.fullmatch("[0-9a-f]{64}", app) and not os.path.lexists(FENCE) and not reserved(now()))
    release = BASE / ("paper-" + revision)
    require(release.resolve(strict=True) == release)
    sys.path.insert(0, str(release / "rebuild"))
    import psycopg
    from deploy import aegis_paper_host as host
    from stocker_batch import alpaca_paper, rc1_budget

    host._runtime(release)
    require(host.release_digest.application(release) == app)
    settings = host._settings(revision, pin, held=True)
    mandate, shadow, journal, market, cfg, cluster, _ = settings
    require(mandate.recurring and host.shadow_host.inspect(
        BASE / "release-0a1c5525d", host.STATE, host.COLLECTOR,
        expected_application=cfg["application_sha256"]) == (shadow, cluster))
    client = client_for(alpaca_paper, market, mandate.paper)
    host._lookup_only(client)
    raw = paper_view._private(STATUS)
    status = json.loads(raw, object_pairs_hook=paper_view.unique)
    with psycopg.connect(journal, connect_timeout=5, autocommit=True, passfile=os.devnull,
                         options="-c default_transaction_read_only=on -c statement_timeout=12000 "
                                 "-c lock_timeout=2000") as db:
        db.read_only = True
        verify_db(db, host.STATE)
        stamp = now()
        if stamp.astimezone(paper_view.NY).date() < mandate.first:
            require(host.rc1_approval.journal_state(db, mandate.paper) == (None, []))
        with rc1_budget.limited(client):
            account = broker_report.account(client, mandate, stamp)
        result, orders = plan(host, settings, db, client, revision, pin, status, strict=strict)
        verify_db(db, host.STATE)
        require(host._settings(revision, pin, held=True) == settings and not os.path.lexists(FENCE)
                and paper_view._private(STATUS) == raw)
    data = dict(first=str(mandate.first), observed=stamp.strftime("%Y-%m-%dT%H:%M:%SZ"), **account,
                plan=dict(opening=status["next_open"], status=result, orders=orders))
    paper_view.validate(data, status["next_open"], now())
    return dict(lineage=status["lineage"], mandate=pin, session=status["session"], target=status["target"], data=data)


def run(revision, pin, app):
    import fcntl
    if reserved(now()):
        return
    fd = os.open(BASE, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if os.path.lexists(FENCE):
            return
        require(OUTPUT.parent.resolve(strict=True) == OUTPUT.parent and os.getuid() == os.geteuid() == 1002)
        try:
            record = collect(revision, pin, app)
        except Exception:
            if not os.path.lexists(FENCE):
                project.publish(OUTPUT, b"{}", FENCE)
            raise
        project.publish(OUTPUT, json.dumps(record, allow_nan=False).encode(), FENCE)
    finally:
        os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run(*sys.argv[1:])
    except Exception:
        raise SystemExit("PAPER display observation unavailable") from None
