"""Offline cases for worker checks. No external process, host or database required."""

from datetime import date, datetime, timedelta, timezone
from importlib import util
import json
from pathlib import Path, PurePosixPath
import unittest
from unittest.mock import Mock, patch

spec = util.spec_from_file_location("max_health", Path(__file__).with_name("max_health.py"))
m = util.module_from_spec(spec)
spec.loader.exec_module(m)


def clock(value):
    return datetime.fromisoformat(value).replace(tzinfo=m.NY)


class Session:
    def __init__(self, d):
        self.d = d

    def date(self):
        return self.d


class Calendar:
    # Early close on Thursday, Christmas on Friday. Then a New Year's closure.
    days = [date.fromisoformat(day) for day in (
        "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30",
        "2026-12-31", "2027-01-04", "2027-01-05")]

    def date_to_session(self, day, direction):
        assert direction == "previous"
        return Session(max(d for d in self.days if d <= day))

    def previous_session(self, day):
        return Session(max(d for d in self.days if d < day))

    def next_session(self, day):
        return Session(min(d for d in self.days if d > day))


def setup(at):
    now = clock(at)
    slots = m.schedule(now, Calendar())
    states = {}
    for unit in m.UNITS.values():
        states[unit + ".timer"] = dict(LoadState="loaded", ActiveState="active", NeedDaemonReload="no",
                                       UnitFileState="enabled", Result="success", Triggers=unit + ".service")
        states[unit + ".service"] = dict(LoadState="loaded", ActiveState="inactive", NeedDaemonReload="no",
                                         UnitFileState="static", Result="success")
    events = []
    accepted = None
    for job, rows in slots.items():
        for stamp, day in rows:
            if job == "close":
                accepted = dict(session=day, lineage="a"*64)
                data = dict(**accepted, voters=60, trading_enabled=False,
                            input_warnings=dict(AEGIS_ACTION_REVIEW=["2027-01-04 XYZ"]))
            else:
                data = dict(status="ready" if job == "preflight" else "verified", opening=day)
            events.append((job, stamp + timedelta(seconds=8), data))
    events.sort(key=lambda r: r[1])
    return dict(now=now, slots=slots, states=states, events=events, accepted=accepted, attention=False, held=False)


def check(fixture, *expected):
    result = m.assess(**fixture)
    if result["issues"] != sorted(expected):
        raise AssertionError((result, expected))
    return result["filled"]


class Workers(unittest.TestCase):
    def test_late_recovery_must_complete_the_same_partial_opening(self):
        f = setup("2026-12-29T13:00")
        for job, _, report in f["events"]:
            if job in {"open", "recover"}:
                report.update(status="partial", purchases=20, filled=2, unknown_orders=0)
        f["states"][m.UNITS["open"] + ".service"].update(ActiveState="failed", Result="exit-code")
        check(f, "open", "recover")
        at = clock("2026-12-29T12:30")
        result = dict(status="verified", opening="2026-12-29", filled=20)
        f["events"].append(("recover", at, result))
        self.assertEqual(check(f), dict(day=result["opening"], count=20))
        check(dict(f, held=True), "hold")
        check(dict(f, attention=True), "close")
        with patch.dict(f["states"][m.UNITS["recover"] + ".service"], Result="exit-code"):
            check(f, "open", "recover")
        with patch.dict(f["events"][-2][2], unknown_orders=1):
            check(f, "open", "recover")
        check(dict(f, events=f["events"][:-2] + f["events"][-1:]), "open", "recover")
        for bad in (dict(filled=19), dict(filled=True), dict(filled=None), dict(status="partial"),
                    dict(unknown_orders=1), dict(unknown_orders=False), dict(purchases=21),
                    dict(opening="2026-12-30"), dict(reason="AEGIS_REVIEW_REQUIRED")):
            with self.subTest(bad=bad), patch.dict(result, bad):
                check(f, "open", "recover")
        for job, when in (("open", at), ("recover", f["now"] + timedelta(seconds=1)),
                          ("recover", at - timedelta(days=1))):
            check(dict(f, events=f["events"][:-1] + [(job, when, result)]), "open", "recover")
        f["events"].append(("recover", at + timedelta(minutes=2), dict(result, status="unknown")))
        check(f, "open", "recover")

    def test_verified_payment_age_and_later_resolution(self):
        for due in ("2026-12-29", "2026-12-31"):
            f = setup("2026-12-29T09:41")
            f["events"][-1][2].update(pending_payments=2, earliest_payment=due)
            check(f)
        f = setup("2026-12-29T09:41")
        f["events"][-1][2].update(pending_payments=1, earliest_payment="2026-12-28")
        check(f, "corporate")
        f["events"][-1][2].update(pending_payments=101)
        check(f, "corporate")
        f = setup("2026-12-29T09:55")
        f["events"][-2][2].update(pending_payments=1, earliest_payment="2026-12-28")
        check(f)
        f["events"][-1][2].update(status="blocked", reason="AEGIS_PAYMENT_UNPROVEN")
        check(f, "corporate", "recover")
        f = setup("2026-12-29T09:41")
        f["events"][-1][2].update(status="blocked", reason="AEGIS_PAYMENT_UNPROVEN")
        check(f, "corporate", "open")

    def test_prelaunch_calendar_and_advisories(self):
        f = setup("2026-12-28T23:51")
        self.assertFalse(f["slots"]["open"] or f["slots"]["recover"])
        self.assertEqual([s.hour for s, _ in f["slots"]["close"]], [17, 19, 21, 23])
        self.assertIsNone(check(f))
        f = setup("2026-12-29T08:49")
        self.assertIsNone(check(f))
        self.assertFalse(f["slots"]["open"])
        f = setup("2026-12-29T10:10")
        for name, clocks in (("preflight", ("08:45", "09:20")), ("open", ("09:32",)),
                              ("recover", ("09:47", "10:05"))):
            self.assertEqual([stamp.strftime("%H:%M") for stamp, _ in f["slots"][name]
                              if stamp.date() == m.FIRST], list(clocks))
        f = setup("2027-01-01T14:00")
        self.assertEqual(f["slots"]["preflight"][-1][1], "2027-01-04")
        self.assertEqual(f["slots"]["open"][-1][1], "2026-12-31")
        self.assertIsNone(check(f))
        self.assertEqual(f["slots"]["open"][-1][0].astimezone(timezone.utc).hour, 14)

    def test_each_missed_timed_run(self):
        for hour, job in (("08:48", "preflight"), ("09:23", "preflight"), ("09:35", "open"),
                          ("09:50", "recover"), ("10:08", "recover"), ("17:23", "close"),
                          ("17:48", "preflight"), ("19:23", "close"), ("23:48", "preflight")):
            with self.subTest(hour=hour):
                f = setup("2026-12-29T" + hour)
                self.assertEqual(f["events"].pop()[0], job)
                check(f, job)
                f["states"][m.UNITS[job] + ".service"]["ActiveState"] = "activating"
                check(f)

    def test_stuck_or_wrong_opening(self):
        f = setup("2026-12-29T09:46")
        event = f["events"].pop()
        f["states"][m.UNITS["open"] + ".service"]["ActiveState"] = "activating"
        check(f, "open")
        f["events"].append((event[0], event[1], dict(event[2], opening="2026-12-30", filled=4)))
        self.assertIsNone(check(f, "open"))

    def test_yesterday_cannot_clear_today(self):
        for day in ("2026-12-29", "2026-12-30"):
            with self.subTest(day=day):
                f = setup(day + "T09:32:01")
                self.assertEqual(f["events"].pop()[0], "open")
                check(f)
                self.assertEqual(f["events"].pop()[0], "preflight")
                check(f, "preflight")
                f["states"]["aegis-max-paper-preflight.service"]["ActiveState"] = "activating"
                check(f, "preflight")
                f["now"] += timedelta(minutes=2)
                check(f, "open", "preflight")
                f["events"].append(("open", f["now"], {"opening": day, "status": "verified"}))
                check(f)

    def test_failures_and_recovery(self):
        f = setup("2026-12-29T09:40")
        f["events"][-1][2]["unknown_orders"] = 1
        check(f, "open")
        for status in ("blocked", "unknown", "partial", "reconciled"):
            with self.subTest(status=status):
                f = setup("2026-12-29T09:35")
                f["events"][-1][2]["status"] = status
                check(f, "open")
                f = setup("2026-12-29T09:50")
                f["events"][-2][2]["status"] = status
                check(f)
                f["events"][-1][2]["status"] = "partial"
                check(f, "open", "recover")

    def test_failed_then_immediate_success(self):
        f = setup("2026-12-29T09:21")
        job, at, report = f["events"][-1]
        f["events"].insert(-1, (job, at - timedelta(seconds=2), dict(report, status="blocked")))
        check(f, "preflight")
        f["now"] += timedelta(minutes=3)
        check(f)

    def test_specific_corporate_failure(self):
        f = setup("2026-12-29T09:39")
        f["events"][-1][2].update(status="blocked", reason="AEGIS_DELIVERY_UNPROVEN")
        check(f, "open", "corporate")
        f["events"][-1][2]["reason"] = "AEGIS_PAPER_HELD"
        check(f, "open")
        f = setup("2027-01-04T09:39")
        self.assertIsNone(check(f))
        f["events"][-1][2].update(status="blocked", reason="AEGIS_PAPER_HELD")
        check(f, "open")
        f["main"] = {"XYZ"}
        check(f, "open", "corporate")
        f["accepted"]["lineage"] = "b"*64
        check(f, "open")

    def test_supplemental_cache_integrity(self):
        target = dict(session="2026-12-28", lineage="a"*64)
        cursor = dict(**target, positions={"s": "1"}, assets={"s": ["XYZ", 1]})
        raw = json.dumps(dict(schema="aegis-max-display/3", cursor=cursor)).encode()
        valid = m.sha256(raw).hexdigest().encode() + raw
        with patch.object(m, "_private", return_value=valid):
            self.assertEqual(m._main(target), {"XYZ"})
            self.assertEqual(m._main(dict(target, lineage="b"*64)), set())
            self.assertEqual(m._main(dict(target, session="2026-12-29")), set())
        with patch.object(m, "_private", return_value=b"0"*64 + raw):
            self.assertEqual(m._main(target), set())
        with patch.object(m, "_private", side_effect=OSError):
            self.assertEqual(m._main(target), set())

    def test_effective_on_failed_close(self):
        f = setup("2027-01-04T17:26")
        f["events"][-1][2].clear()
        f["attention"] = True
        f["accepted"]["session"] = "2026-12-31"
        check(f, "close")
        f["events"][-1][2]["stage"] = "roll"
        check(f, "close", "corporate")

    def test_close_attention_and_trading_hold(self):
        f = setup("2026-12-29T22:50")
        check(f)
        check(dict(f, held=True), "hold")
        check(dict(f, attention=True), "close")
        check(dict(f, accepted=dict(f["accepted"], session="2026-12-28")), "close")
        for bad in (dict(session="2026-12-28"), dict(voters=1), dict(trading_enabled=True)):
            with patch.dict(f["events"][-2][2], bad):
                check(f, "close")

    def test_incident_or_manual_hold_survives_successful_jobs(self):
        f = setup("2026-12-29T13:00")
        status = dict(f["accepted"], voters=60, trading_enabled=False, next_open="2026-12-29")
        with (patch.dict("sys.modules", exchange_calendars=Mock(get_calendar=lambda *a, **kw: Calendar())),
              patch.object(m, "_units", return_value=f["states"]),
              patch.object(m, "_events", return_value=f["events"]),
              patch.object(m, "_private", return_value=json.dumps(status)) as read,
              patch.object(m.os.path, "lexists") as exists):
            for marker in (m.BASE / "max-incident.json", m.BASE / "paper-state/HOLD", None):
                with self.subTest(marker=marker):
                    read.reset_mock()
                    exists.side_effect = lambda path, stop=marker: path == stop
                    self.assertEqual(m.observe(f["now"]), dict(issues=["hold"] if marker else [], filled=None))
                    read.assert_called_once_with(m.MODEL / "status.json")

    def test_schedule_health(self):
        f = setup("2026-12-29T09:39")
        unit = "aegis-max-paper-open"
        check(f)
        for field, bad in (("ActiveState", "inactive"), ("UnitFileState", "disabled"),
                           ("Triggers", "other.service"), ("NeedDaemonReload", "yes"),
                           ("LoadState", "not-found"), ("Result", "failed")):
            with self.subTest(field=field), patch.dict(f["states"][unit + ".timer"], {field: bad}):
                check(f, "schedule")
        with patch.dict(f["states"][unit + ".service"], Result="exit-code"):
            check(f, "open")
        with patch.dict(f["states"]["aegis-max-display-paper.service"], Result="exit-code"):
            check(f, "paper")

    def test_independent_stop_if_scheduled_checks_fail(self):
        now = clock("2026-12-29T17:22")
        with (patch.object(m, "_checks", side_effect=ValueError("private details")),
              patch.object(m.os.path, "lexists") as exists):
            for marker in (m.BASE / "max-incident.json", m.BASE / "paper-state/HOLD"):
                exists.side_effect = lambda path, stop=marker: path == stop
                self.assertEqual(m.observe(now), dict(issues=["hold", "schedule"], filled=None))
            exists.side_effect = None
            exists.return_value = False
            with self.assertRaises(ValueError):
                m.observe(now)

    def test_only_explicit_fills(self):
        f = setup("2026-12-29T09:26")
        f["events"][-1][2].update(status="blocked", filled=20)
        self.assertIsNone(check(f, "preflight"))
        f = setup("2026-12-29T09:39")
        row = f["events"][-1][2]
        row["purchases"] = 20
        f["events"][-2][2]["filled"] = 22
        for n in (None, "3", 101, False, True, -1, 0):
            row["filled"] = n
            self.assertIsNone(check(f))
        row.update(filled=5, status="partial", reason="example")
        self.assertEqual(check(f, "open"), dict(day="2026-12-29", count=5))
        f = setup("2026-12-29T10:11")
        f["events"][-1][2]["filled"] = 20
        self.assertEqual(check(f), dict(day="2026-12-29", count=20))
        f["now"] = clock("2026-12-30T08:00")
        self.assertIsNone(check(f))

    def test_trust_only_unit_stdout(self):
        stamp = clock("2026-12-29T09:35")
        body = json.dumps(dict(status="verified", opening="2026-12-29", filled=3))
        row = dict(_SYSTEMD_USER_UNIT="aegis-max-paper-open.service", _TRANSPORT="stdout",
                   MESSAGE=body, __REALTIME_TIMESTAMP=str(int(stamp.timestamp() * 1e6)))
        stream = [row, dict(row, _SYSTEMD_USER_UNIT="other"), dict(row, _TRANSPORT="journal"),
                  dict(row, __REALTIME_TIMESTAMP="0"), dict(row, MESSAGE="not a result")]
        with patch.object(m, "_run", return_value="\n".join(map(json.dumps, stream))):
            self.assertEqual(m._events(stamp - timedelta(minutes=1), stamp), [("open", stamp, json.loads(body))])

    def test_bound_destination(self):
        class FakePath(PurePosixPath):
            def resolve(self, strict=False):
                return self

            def is_symlink(self):
                return False

        expected = FakePath("/mnt/c/Users/example/AppData/Local/AegisMax/state/health.json")
        data = f"DESTINATION={expected.with_name('view.json')}".encode()
        with patch.object(m, "Path", FakePath), patch.object(m, "_private", return_value=data):
            m._destination(expected)
            with self.assertRaises(ValueError):
                m._destination(expected.with_name("view.json"))
            with self.assertRaises(ValueError):
                m._destination(FakePath(str(expected).replace("example", "other")))
            with patch.object(FakePath, "is_symlink", return_value=True), self.assertRaises(ValueError):
                m._destination(expected)
        with patch.object(m, "Path", FakePath), patch.object(m, "_private", return_value=data.replace(b"AegisMax", b"Other")):
            with self.assertRaises(ValueError):
                m._destination(FakePath(str(expected).replace("AegisMax", "Other")))

    def test_unit_groups(self):
        raw = "Id=aegis-max-daily.timer\nActiveState=active\n\nId=aegis-max-daily.service\nActiveState=inactive"
        with patch.object(m, "_run", return_value=raw):
            states = m._units()
        self.assertEqual(states["aegis-max-daily.timer"]["ActiveState"], "active")
        self.assertEqual(states["aegis-max-daily.service"]["ActiveState"], "inactive")


if __name__ == "__main__":
    unittest.main()
