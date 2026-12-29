"""Dated and recurring Aegis Max PAPER authority for the isolated Testudo user."""

from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
from uuid import UUID

if __name__ == "__main__":
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy import aegis_incident, aegis_paper_source as source, aegis_paper_timer as timer
from deploy import paper_host, release_digest, shadow_host, testudo_host
from deploy.shadow_host import private, require
from stocker_batch import aegis_paper as paper, disputes, paper_morning, paper_orders, rc1_approval, rc1_paper_check
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import CALENDAR_END, PlanningRefused, closing_calendar

STATE = timer.BASE / "state"
COLLECTOR = "0a1c5525d8064d311d4073591555d73a1a1dcf32"
DAY = date(2026, 12, 29)
RECURRING = "AEGIS_MAX_PAPER_DAILY_V1"
SUCCESS = {"check": "checked", "preflight": "ready", "open": "verified", "recover": "verified"}
TEMPORARY_PREFLIGHT = {"PAPER_BROKER_UNAVAILABLE", "RC1_OPENING_BUSY", "AEGIS_WINDOW_CLOSED"}


def _runtime(release):
    require(os.getuid() == os.geteuid() == 1002 and pwd.getpwuid(1002).pw_name == "stocker-testudo")
    require(sys.flags.isolated and sys.flags.dont_write_bytecode and Path(sys.executable) == timer.RUNTIME)
    runner = Path(__file__)
    require(runner == runner.resolve(strict=True) == release / "rebuild/deploy/aegis_paper_host.py")
    require(not any(key.startswith(("PG", "APCA_", "STOCKER_", "ALPACA_")) for key in os.environ))


def _read(path):
    private(path, stat.S_IFREG | 0o600)
    fd = os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and info.st_mode == stat.S_IFREG | 0o600
                and info.st_nlink == 1 and 0 < info.st_size <= 2048)
        raw = src.read(2049)
        require(len(raw) == info.st_size and os.path.samestat(path.lstat(), info))
        return raw


def _mandate(revision, pin, *, held=False):
    release = timer.release(revision, pin)
    for path in (timer.BASE, timer.WORK, release):
        private(path, stat.S_IFDIR | 0o700)
    require(held or not aegis_incident.held(timer.BASE))
    raw = _read(timer.WORK / "mandate.json")
    require(sha256(raw).hexdigest() == pin)
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
    account, bill = UUID(data["paper"]), UUID(data["bill"])
    require(account.int and bill.int and account != bill)
    app = _read(release / "APP_SHA256").decode("ascii").strip()
    require(_read(release / "REVISION").decode("ascii").strip() == revision
            and release_digest.application(release) == app)
    collector = data["collector"]
    require(re.fullmatch("[0-9a-f]{64}", collector))
    daily = data["mode"] == RECURRING
    require(data == dict(mode=RECURRING if daily else "AEGIS_MAX_PAPER_FIRST_V1", revision=revision,
                         app=app, collector=collector, paper=str(account), bill=str(bill),
                         first=str(DAY), last=None if daily else str(DAY), cash="124999.68"))
    end = CALENDAR_END - timedelta(days=1) if daily else DAY
    return paper.Mandate(account, bill, DAY, end, Decimal(data["cash"]), recurring=daily), collector


def _settings(revision, pin, *, held=False):
    mandate, cluster_pin = _mandate(revision, pin, held=held)
    cfg = testudo_host._disabled(STATE)
    require(cfg["certified_for_trading"] is False and cfg["revision"] == COLLECTOR)
    collector = timer.BASE / "release-0a1c5525d"
    shadow = shadow_host.local_settings(collector, STATE, COLLECTOR)
    require(UUID(shadow["STOCKER_RC1_SHADOW_ACCOUNT"]) not in (mandate.paper, mandate.bill))
    endpoint = (STATE / "socket/.s.PGSQL.5432").lstat()
    require(endpoint.st_uid == os.getuid() and stat.S_ISSOCK(endpoint.st_mode))
    for name in ("market.env", "paper.env", "shadow.env"):
        require((STATE / name).lstat().st_nlink == 1)
    journal, market = paper_host._settings(STATE, mandate)
    # The supervised session must keep the local endpoint inspected at startup.
    return mandate, shadow, journal, market, cfg, cluster_pin, (endpoint.st_dev, endpoint.st_ino)


def _database(db):
    require(db.info.host == str(STATE / "socket") and 160000 <= db.info.server_version < 170000)
    require(db.execute("""
        SELECT current_database(), current_user, current_setting('listen_addresses'),
               inet_server_addr() IS NULL, current_setting('transaction_read_only'),
               current_setting('fsync'), current_setting('full_page_writes'),
               current_setting('synchronous_commit'),
               has_table_privilege('stocker_rebuild.paper_plan_approvals','UPDATE')
    """).fetchone() == ("paper", "rc1_paper", "", True, "off", "on", "on", "on", True))


def _lookup_only(client):
    # These clients are local to one invocation. Keep the budget on the same object.
    request = client.request

    def lookup(path, *, order=None, allow_missing=False):
        if order is not None:
            raise PaperReadBlocked("AEGIS_LOOKUP_ONLY")
        return request(path, allow_missing=allow_missing)

    client.request = lookup


def _opening(action, mandate):
    if not mandate.recurring or action == "check":
        return DAY
    now = paper_morning.utcnow()
    today = now.astimezone(paper_orders.MARKET_ZONE).date()
    cal = closing_calendar(today)
    if not cal.is_session(today):
        return None
    day = today
    if action == "preflight" and now >= cal.session_close(today).to_pydatetime():
        day = cal.next_session(today).date()
    require(mandate.first <= day <= mandate.last)
    return day


def _window(action, day=DAY):
    if action == "check":
        return
    now = paper_morning.utcnow()
    cal = closing_calendar(day)
    start = cal.session_open(day).to_pydatetime()
    if action == "preflight":
        allowed = cal.session_close(cal.previous_session(day)).to_pydatetime() <= now < start
    elif action == "recover":
        allowed = start + paper_orders.OPENING_WINDOW <= now < cal.session_close(day).to_pydatetime()
    else:
        allowed = action == "open" and start + timedelta(minutes=2) <= now < start + paper_orders.OPENING_WINDOW
    if not allowed:
        raise PaperReadBlocked("AEGIS_WINDOW_CLOSED")


def _session(action, revision, pin, settings, close, *, held=False):
    require(not held or action == "recover")
    mandate, shadow, journal, market = settings[:4]
    collector = shadow["STOCKER_PLANNING_DSN"]

    def authorize(db):
        try:
            require(action == "check" or not os.path.lexists(timer.BASE / "max-switch.pending"))
            _database(db)
            require(_settings(revision, pin, held=held) == settings)
            if close is not None:
                source.current(close, recovery=action == "recover")
            return mandate
        except Exception:
            raise PaperReadBlocked("RC1_AUTOMATION_HELD") from None

    def execute(db, client):
        require(client.account_id == mandate.paper)
        authorize(db)
        if mandate.recurring and action != "check":
            day = _opening(action, mandate)
            require(day and close.reading.next_open == day)
            _window(action, day)
        else:
            day = DAY
            _window(action)
        if action == "check":
            with rc1_paper_check.planning_guard(collector, DAY), disputes.approval_lock(db, db):
                require(not rc1_approval._journal(db, mandate.paper) and not disputes.paper_held(db, db, DAY))
            return dict(status="checked")
        require(close is not None)
        if action != "open":
            _lookup_only(client)
        worker = {"preflight": paper.preflight, "open": paper.opening, "recover": paper.recover}[action]
        try:
            options = {"held": True} if held else {}
            if action == "recover" and not held and mandate.recurring and day > mandate.first:
                options["complete"] = source.require_complete
            return worker(db, client, mandate, authorize, close, collector, **options)
        except PaperReadBlocked as exc:
            if str(exc) != "AEGIS_OPENING_INCOMPLETE":
                raise
            return dict(status="blocked", reason=str(exc), **paper.aegis_observation.counts(db, mandate, day))

    env = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(market)
        os.environ["STOCKER_RC1_DIRECTORY"] = shadow["STOCKER_RC1_DIRECTORY"]
        return paper_orders.run_paper_session(journal, execute, supervised=True, wait_for_lock=False)
    finally:
        os.environ.clear()
        os.environ.update(env)


def _report(action, result, day=DAY):
    status = result.get("status")
    unknown = result.get("unknown_orders", 0)
    if type(unknown) is not int or not 0 <= unknown <= 100 or (status == SUCCESS[action] and unknown):
        status = "unknown"
    if status not in {SUCCESS[action], "blocked", "unknown", "partial", "reconciled"}:
        return dict(status="unknown", reason="AEGIS_REVIEW_REQUIRED")
    public = dict(status=status, opening=str(day))
    reason = result.get("reason")
    if isinstance(reason, str) and re.fullmatch("(?:RC1|PAPER|TESTUDO|AEGIS|PLAN)_[A-Z_0-9]{1,60}", reason):
        public["reason"] = reason
    for key in ("proposed", "purchases", "sales", "filled", "unknown_orders", "pending_payments"):
        value = result.get(key)
        if type(value) is int and value >= 0 and (key == "pending_payments" or value <= 100):
            public[key] = value
    earliest = result.get("earliest_payment")
    if public.get("pending_payments") and isinstance(earliest, str):
        try:
            if date.fromisoformat(earliest).isoformat() == earliest:
                public["earliest_payment"] = earliest
        except ValueError:
            pass
    orders = public.get("sales", 0) + public.get("purchases", 0)
    if status == "verified" and orders and public.get("filled") != orders:
        public.update(status="unknown", reason="AEGIS_REVIEW_REQUIRED")
    if status in ("blocked", "reconciled") and 0 < public.get("filled", 0) < orders:
        public["status"] = "partial"
        public.setdefault("reason", "AEGIS_OPENING_INCOMPLETE")
    if action == "recover" and public.get("reason") == "AEGIS_HELD_ORDER_OBSERVED":
        observed = result.get("broker_status")
        if observed in ("accepted", "new", "pending_new", "partially_filled",
                        "filled", "canceled", "expired", "rejected"):
            public["broker_status"] = observed
    exposure = result.get("exposure")
    if status == "ready" and isinstance(exposure, str) and re.fullmatch(r"[01](?:\.\d{1,28})?", exposure):
        if Decimal(exposure) <= 1:
            public["exposure"] = exposure
    return public


def _finish(action, revision, report):
    if action == "check" or report["status"] == SUCCESS[action]:
        return report
    if (action == "preflight" and report["status"] == "blocked"
            and report.get("reason") in TEMPORARY_PREFLIGHT
            and not report.get("unknown_orders") and not report.get("filled")):
        return report
    try:
        aegis_incident.record(timer.BASE, action, revision, report)
    except OSError:
        return dict(report, reason="AEGIS_INCIDENT_WRITE_FAILED")
    return report


def run(action, revision, pin):
    stage = "AEGIS_INSTALL_HELD"
    try:
        require(action in SUCCESS)
        _runtime(timer.release(revision, pin))
        require(action == "check" or not os.path.lexists(timer.BASE / "max-switch.pending"))
        held = aegis_incident.held(timer.BASE)
        require(not held or action == "recover")
    except (Exception, KeyboardInterrupt):
        return dict(status="blocked", reason=stage)
    day = None
    try:
        settings = _settings(revision, pin, held=held)
        mandate, shadow, _, _, cfg, cluster_pin, _ = settings
        # Verify the original collector application and checksum-enabled local cluster once.
        actual, identity = shadow_host.inspect(timer.BASE / "release-0a1c5525d", STATE, COLLECTOR,
                                               expected_application=cfg["application_sha256"])
        require(actual == shadow and identity == cluster_pin)
        day = _opening(action, mandate)
        if day is None:
            return dict(status="holiday")
        if mandate.recurring:
            _window(action, day)
        else:
            _window(action)
        stage = "AEGIS_SOURCE_HELD"
        if action == "preflight" and aegis_incident.present(timer.BASE / "research/max-state/ATTENTION"):
            # An incomplete daily close has its own alert and retry policy.
            return dict(status="blocked", reason=stage)
        options = {"continuation": True} if mandate.recurring and day > mandate.first else {}
        gate = nullcontext() if action == "check" else source.locked(
            day, mandate.bill, recovery=action == "recover", **options)
        with gate as close:
            stage = "AEGIS_SESSION_HELD"
            result = _session(action, revision, pin, settings, close, held=held)
            public = _report(action, result, day)
            return public if held else _finish(action, revision, public)
    except (PlanningRefused, PaperReadBlocked) as exc:
        reason = exc.reason if isinstance(exc, PlanningRefused) else str(exc)
        public = _report(action, dict(status="blocked", reason=reason), day)
        if day is None:
            public.pop("opening", None)
    except (Exception, KeyboardInterrupt) as exc:
        if action == "preflight" and stage == "AEGIS_SOURCE_HELD" and isinstance(exc, BlockingIOError):
            return dict(status="blocked", reason=stage)
        if stage == "AEGIS_SESSION_HELD" and action in ("open", "recover"):
            public = dict(status="unknown", reason="AEGIS_REVIEW_REQUIRED")
        else:
            public = dict(status="blocked", reason=stage)
    return public if held else _finish(action, revision, public)


def main(args):
    if len(args) != 3 or args[0] not in SUCCESS:
        print('{"status":"blocked","reason":"AEGIS_ARGUMENTS_INVALID"}')
        return 1
    result = run(*args)
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] not in (SUCCESS[args[0]], "holiday"))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
