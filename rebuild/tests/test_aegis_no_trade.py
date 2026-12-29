"""A missed Max opening can be certified only with positive evidence of an empty plan."""
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs

import pytest

from stocker_batch import aegis_paper, aegis_quiet, execution, paper_coordination, paper_morning, rc1_approval
from stocker_batch import rc1_supervised
from stocker_batch.alpaca_paper import PaperReadBlocked
from stocker_batch.planning import closing_calendar
from test_aegis_continuation import _start, _following, _args, _advance
from test_rc1_approval import journal


def _missed(db, monkeypatch, *, target=.375, rotate=False):
    broker, mandate, previous = _start(db, monkeypatch)
    close = _following(broker, previous, target, rotate=rotate)
    _advance(broker, monkeypatch)
    now = closing_calendar(broker.session).session_open(broker.session).to_pydatetime() + timedelta(minutes=17)
    broker.timestamp = now.isoformat()
    monkeypatch.setattr(paper_morning, "utcnow", lambda: now)

    def authorize(connection):
        assert connection.execute("SHOW transaction_read_only").fetchone() == ("off",)
        return mandate

    return db, broker, mandate, authorize, close, "planning"


@pytest.mark.parametrize("fault", ["none", "canceled", "late_order", "malformed", "missing_copy", "clock",
                                   "rollback", "held", "rotation", "resize", "offline", "cash", "source", "issuer"])
def test_no_order_recovery(journal, monkeypatch, fault):
    args = _missed(journal, monkeypatch, rotate=fault == "rotation", target=0. if fault == "resize" else .375)
    _, broker, mandate, _, close, _ = args
    start = dict(broker.accepted)
    day = broker.session
    checks = []
    verified = []
    original = broker.request
    verify = rc1_supervised._verify
    issuers = aegis_quiet._issuers

    def after(*args):
        value = verify(*args)
        verified.append(value)
        if fault == "rollback":
            raise PaperReadBlocked("TEST_FAIL_AT_COMMIT")
        return value

    def check_source(source):
        assert source is close
        if fault == "missing_copy" or (verified and fault == "source"):
            raise PaperReadBlocked("AEGIS_SOURCE_HELD")

    def request(path, **kwargs):
        assert kwargs.get("order") is None
        if path.startswith("/v2/orders?status=all"):
            params = parse_qs(path.split("?")[1])
            assert params["limit"] == ["1"] and len(params["after"]) == 1
            checks.append(path)
            if fault == "canceled" or (verified and fault == "late_order"):
                return [dict(status="canceled", filled_qty="0")]
            if fault == "malformed":
                return {}
            if fault == "offline":
                raise PaperReadBlocked("PAPER_BROKER_UNAVAILABLE")
            return []
        result = original(path, **kwargs)
        if fault == "clock" and verified and path == "/v2/clock":
            return dict(result, is_open=False)
        return result

    if fault == "cash":
        broker.cash += Decimal("0.01")

    def count(table):
        return journal.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    tables = (paper_coordination.APPROVALS, execution.PREFLIGHT, execution.INTENTS, paper_coordination.CLAIMS)
    before = list(map(count, tables))
    with monkeypatch.context() as local:
        local.setattr(broker, "request", request)
        local.setattr(rc1_supervised, "_verify", after)
        if fault == "issuer":
            local.setattr(aegis_quiet, "_issuers", lambda *a: {} if verified else issuers(*a))
        if fault != "none":
            with pytest.raises(PaperReadBlocked):
                aegis_paper.recover(*args, held=fault == "held", complete=check_source)
            assert list(map(count, tables)) == before
            assert not paper_coordination.find_session_approval(journal, mandate.paper, day)
            if fault in ("source", "issuer", "clock", "rollback", "late_order"):
                assert verified
        else:
            result = aegis_paper.recover(*args, complete=check_source)
            assert result["status"] == "verified" and result["filled"] == 0
            assert result["reason"] == "AEGIS_NO_TRADE_VERIFIED"
            assert len(checks) == 2 and len(set(checks)) == 1
            assert not rc1_approval.pending(journal)
            assert aegis_paper.recover(*args, complete=check_source)["filled"] == 0
            assert [count(t) - n for t, n in zip(tables, before)] == [1, 1, 0, 0]
        assert broker.accepted == start
    if fault == "none":
        next_close = _following(broker, close, .375)
        _advance(broker, monkeypatch)
        assert aegis_paper.opening(*_args(journal, broker, mandate, next_close))["status"] == "verified"
        assert broker.accepted == start


@pytest.mark.parametrize("change", ["skew", "too_early", "hold", "without_copies", "issue", "unavailable"])
def test_recovery_does_not_extend_dispatch_or_replace_a_guard(journal, monkeypatch, change):
    args = _missed(journal, monkeypatch)
    _, broker, mandate, _, close, _ = args
    day = broker.session
    prior = dict(broker.accepted)
    original = broker.request

    def request(path, **kw):
        assert kw.get("order") is None
        if path == "/v2/clock" and change == "skew":
            return dict(original(path, **kw), timestamp=(paper_morning.utcnow() - timedelta(seconds=3)).isoformat())
        if path.startswith("/v2/orders?status=all"):
            return []
        return original(path, **kw)

    monkeypatch.setattr(broker, "request", request)
    if change == "too_early":
        early = paper_morning.utcnow() - timedelta(minutes=3)
        monkeypatch.setattr(paper_morning, "utcnow", lambda: early)
    if change == "hold":
        monkeypatch.setattr(aegis_quiet.disputes, "paper_held", lambda *a: True)
    if change == "issue":
        from stocker_batch import rc1_admission
        monkeypatch.setattr(rc1_admission, "_resolve", lambda *a: {})
    if change == "unavailable":
        args = (*args[:3], lambda _: None, *args[4:])
    with pytest.raises(PaperReadBlocked):
        aegis_paper.recover(*args, complete=None if change == "without_copies" else lambda _: None)
    assert not paper_coordination.find_session_approval(journal, mandate.paper, day)
    assert broker.accepted == prior
    with pytest.raises(PaperReadBlocked):
        aegis_quiet.Reads(broker, lambda: None, day).request("/v2/orders", order={})


def test_scheduled_recovery_has_no_submission_capability(journal, monkeypatch, tmp_path):
    from deploy import aegis_paper_host as host

    _, broker, mandate, authorize, close, _ = _missed(journal, monkeypatch)
    previous = dict(broker.accepted)
    copies = []
    original = broker.request
    settings = (mandate, {"STOCKER_PLANNING_DSN": "planning", "STOCKER_RC1_DIRECTORY": str(tmp_path)},
                "offline", {})

    def request(path, **kwargs):
        assert kwargs.get("order") is None
        if path.startswith("/v2/orders?status=all"):
            return []
        return original(path, **kwargs)

    def session(name, work, *, supervised, wait_for_lock):
        assert name == "offline" and supervised and not wait_for_lock
        return work(journal, broker)

    def source(current, *, recovery):
        assert current is close and recovery

    monkeypatch.setattr(broker, "request", request)
    monkeypatch.setattr(host.timer, "BASE", tmp_path)
    monkeypatch.setattr(host, "_database", authorize)
    monkeypatch.setattr(host, "_settings", lambda *a, **kw: settings)
    monkeypatch.setattr(host.source, "current", source)
    monkeypatch.setattr(host.source, "require_complete", copies.append)
    monkeypatch.setattr(host.paper_orders, "run_paper_session", session)
    result = host._session("recover", "release", "pin", settings, close)
    assert host._report("recover", result, broker.session) == dict(
        opening=str(broker.session), reason="AEGIS_NO_TRADE_VERIFIED", status="verified", filled=0)
    assert copies == [close, close] and previous == broker.accepted
    with pytest.raises(PaperReadBlocked, match="AEGIS_LOOKUP_ONLY"):
        broker.request("/v2/orders", order={})
