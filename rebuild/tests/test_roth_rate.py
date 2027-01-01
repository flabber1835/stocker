"""An offline diagnosis of a native conflict is never a repair."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from types import SimpleNamespace as NS
from uuid import UUID
from zipfile import ZipFile

import numpy as np
import pytest

from aegis_backup import archive, archive_commit, archive_store
from aegis_capture import rate
from deploy import aegis_ownership as proof
from stocker_batch import aegis_amendments, aegis_journal as log
from test_aegis_ownership import _arrays
import test_roth_collect as c
from test_roth_collect import setup
from test_roth_preserve import _exercise, december


@pytest.fixture
def saved(request, monkeypatch, tmp_path):
    # Generate both records with the original native collector. Keep the
    # decimal token unquoted, including its trailing zeroes.
    token, currency = getattr(request, "param", ("1.230000000000000001", "USD"))
    old_init, old_market = c.Feed.__init__, c.Feed.market

    def init(self):
        old_init(self)
        self.assets = [c._asset(1, "ESLT")]
        self.rate = "1.2300"

    def market(self, path):
        raw = old_market(self, path)
        if path.startswith("/v1/corporate-actions?"):
            page = json.loads(raw)
            for row in page["corporate_actions"]["cash_dividends"]:
                row.update(symbol="ESLT", cusip="037833100", ex_date="2026-12-21",
                           record_date="2026-12-21", payable_date="2027-01-05",
                           foreign=True, special=False, rate="VALUE", currency=currency)
            return json.dumps(page).replace('"VALUE"', self.rate).encode()
        return raw

    monkeypatch.setattr(c.Feed, "__init__", init)
    monkeypatch.setattr(c.Feed, "market", market)
    prior, state, feed = request.getfixturevalue("december")
    key, = state["assets"]
    state["assets"][key].update(sid="7", cusip="037833100")
    state["books"]["main"].book.holdings[0].security_id = "7"
    for i in range(59):
        state["books"][i] = NS(book=NS(holdings=(), claims=(), entries=()))
    feed.rate = token
    assert _exercise(tmp_path, (prior, state, feed)) == (
        "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate")
    frame = tmp_path / "day"
    shared = tmp_path / "shared"
    pins = dict(close="2026-12-30", shared_sha256="a" * 64, lineage="b" * 64)
    result = dict(pins, status="retained", recovery_hold=True, trading_enabled=False, voters=60, books=60)
    root = tmp_path / "scratch"
    root.mkdir(mode=0o700)
    checkpoint = bytearray(pins["lineage"].encode() + b"checkpoint")

    def restore(folder, digest, lineage, *, retain):
        assert (folder, digest, lineage, retain) == (shared, "a" * 64, "b" * 64, root / "held")
        (retain / "replay").mkdir(parents=True, mode=0o700)
        log.write(retain / "replay/latest.gz", checkpoint)
        return result

    def previous(folder, digest, source):
        assert (folder, digest, source) == (shared, "c" * 64, root / "previous")
        source.mkdir(mode=0o700)

    load = rate._rate_load

    def read(folder, day):
        if day == c.PRIOR:
            assert folder.is_dir() and folder == root / "previous"
            return prior, None
        return load(folder, day)

    monkeypatch.setattr(archive_commit, "references", lambda *a: (set(), {c.PRIOR: "c" * 64}))
    monkeypatch.setattr(archive, "restore", restore)
    monkeypatch.setattr(archive_store, "open_into", previous)
    monkeypatch.setattr(log, "unpack", lambda data: state if data == b"checkpoint" else None)
    monkeypatch.setattr(rate, "_rate_load", read)
    return NS(args=(shared, pins, frame, root, c.envelope.frame_digest(frame)),
              state=state, result=result, previous=prior, key=key, checkpoint=checkpoint)


@pytest.mark.parametrize(("saved", "report"), [
    (("1.230000000000000001", "USD"), "1.230000000000000001|USD|2027-01-05|CHANGED"),
    (("1.23", None), "1.23|XXX|2027-01-05|EQUAL"),
], indirect=["saved"])
def test_native_rates_do_not_change_the_saved_frame_or_clear_the_hold(saved, report):
    assert rate.review(*saved.args) == "R540|1.2300|" + report + "|UNKNOWN|NO"
    assert c.envelope.frame_digest(saved.args[2]) == saved.args[-1]
    assert saved.result["recovery_hold"] is True and saved.result["trading_enabled"] is False
    assert not saved.args[0].exists()


@pytest.mark.parametrize("fault", [
    "stale", "bad-frame", "substitute", "lineage", "disabled-hold", "missing-book", "different-cusip",
    "ambiguous", "other-field", "multiple", "no-conflict", "private-error", "wrong-id", "wrong-event",
    "currency", "type", "tiny", "huge", "zero", "negative", "bad-date", "projected", "early",
])
def test_refuse_substitution_and_incomplete_or_invalid_comparisons(saved, monkeypatch, fault):
    _, pins, frame, _, digest = saved.args
    rows = saved.previous.actions.groups["cash_dividends"]
    old, = rows
    if fault == "stale":
        pins["close"] = "2026-12-29"
    elif fault == "bad-frame":
        digest = "d" * 64
    elif fault == "substitute":
        (frame / "context.json").write_bytes(b"{}")
        digest = c.envelope.frame_digest(frame)
    elif fault == "lineage":
        saved.checkpoint[:64] = b"e" * 64
    elif fault == "disabled-hold":
        saved.result["recovery_hold"] = False
    elif fault == "missing-book":
        del saved.state["books"][58]
    elif fault == "different-cusip":
        saved.state["assets"][saved.key]["cusip"] = "594918104"
    elif fault in ("ambiguous", "multiple"):
        extra = dict(old)
        if fault == "multiple":
            extra["id"] = str(UUID(int=58))
        saved.previous.actions.groups["cash_dividends"] = [old, extra]
    elif fault == "no-conflict":
        monkeypatch.setattr(aegis_amendments, "screen", lambda *a, **kw: None)
    elif fault == "projected":
        screen = aegis_amendments.screen

        def project(state, record, previous, *args, **kwargs):
            groups = dict(previous.groups, cash_dividends=[dict(old, rate=Decimal("1.25"))])
            return screen(state, record, replace(previous, groups=groups), *args, **kwargs)

        monkeypatch.setattr(aegis_amendments, "screen", project)
    elif fault == "early":
        load = rate._rate_load

        def early(folder, day):
            record, context = load(folder, day)
            if day == c.DAY:
                receipt = record.receipt.model_copy(update={"captured_at": c.START - timedelta(minutes=61)})
                record = replace(record, receipt=receipt)
            return record, context

        monkeypatch.setattr(rate, "_rate_load", early)
    elif fault == "private-error":
        def fail(*args, **kwargs):
            raise RuntimeError("PRIVATE")
        monkeypatch.setattr(archive, "restore", fail)
    elif fault in ("other-field", "wrong-id", "wrong-event"):
        old.update({"other-field": dict(special=True), "wrong-id": dict(id=str(UUID(int=99))),
                    "wrong-event": dict(ex_date="2026-12-22")}[fault])
    else:
        patch = {"currency": dict(currency="EUR"), "type": dict(rate="1.23"),
                 "tiny": dict(rate=Decimal("1e-19")), "huge": dict(rate=Decimal("1e8")),
                 "zero": dict(rate=Decimal(0)), "negative": dict(rate=Decimal(-1)),
                 "bad-date": dict(payable_date="2026-12-20")}[fault]
        old.update(patch)
        load = rate._rate_load

        def altered(folder, day):
            record, context = load(folder, day)
            if day == c.DAY:
                row, = record.actions.groups["cash_dividends"]
                row.update({k: v for k, v in patch.items() if k != "rate"})
            return record, context

        monkeypatch.setattr(rate, "_rate_load", altered)
    with pytest.raises(ValueError, match="^Unverified rate evidence$"):
        rate.review(*saved.args[:-1], digest)


@pytest.mark.parametrize("case", ["new-holding", "helper", "receivable", "other"])
def test_scan_all_books_and_unpaid_rights_separately_from_pre_ex_ownership(saved, case):
    state = saved.state
    if case in ("helper", "other"):
        state["books"][58].book.claims = (NS(security_id="7" if case == "helper" else "8"),)
    if case == "receivable":
        state["receivables"] = {"right": {"sid": "7"}}
    assert rate._rate_exposure(state, saved.previous, saved.previous, {}, "037833100", saved.args[3] / "missing") == (
        "UNKNOWN", "YES" if case in ("helper", "receivable") else "NO")


@pytest.mark.parametrize("case", ["unlinked", "conflict", "completed", "linked"])
def test_missing_identity_proof_cannot_report_absence(saved, monkeypatch, case):
    asset = saved.state["assets"][saved.key]
    del asset["cusip"]
    terms = {} if case == "unlinked" else {"cusips": {saved.key: "037833100"}}
    if case == "conflict":
        asset["issuer_conflict"] = True
    if case == "completed":
        terms["completed"] = {"ESLT": {}}
    monkeypatch.setattr(rate, "_rate_ownership", lambda *a: "NO")
    result = rate._rate_exposure(saved.state, saved.previous, saved.previous, terms, "037833100", None)
    assert result == ("NO" if case == "linked" else "UNKNOWN", "NO")


def _ownership_snapshot(tmp_path, monkeypatch, case="none"):
    first, prior, ex, end = days = ["2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]
    monkeypatch.setattr(proof, "START", date.fromisoformat(first))
    monkeypatch.setattr(proof.aegis_max, "BOUNDARY", date.fromisoformat(end))
    path = tmp_path / "reviewed.zip"
    names = {first: np.zeros((4, 20), dtype="<u2"), prior: np.zeros((1, 20), dtype="<u2")}
    if case in ("main", "bad-qty"):
        names[first][1, 1] = 7
    if case == "retiring":
        names[prior][0, 2] = 7
    if case == "ex-only":
        names[first][2, 0] = 7
    if case == "missing":
        del names[prior]
    amounts = {k: (v > 0).astype("<f8") for k, v in names.items()}
    if case == "bad-qty":
        amounts[first][1, 1] = 0
    with ZipFile(path, "w") as z:
        z.writestr("books/sessions.txt", "\n".join(days))
        z.writestr("books/book-index.csv", f"start,end,sessions\n{first},{end},4\n{prior},{prior},1")
        z.writestr("books/roster.csv",
                   f"family,name,start,end\ndirect,main,{first},{end}\nhistorical,retiring,{prior},{prior}")
        z.writestr("inputs/symbols.csv", "sid,ticker\n7,ESLT" + ("\n8,ESLT" if case == "alias" else ""))
        z.writestr("books/held.npz", _arrays(names))
        z.writestr("books/qty.npz", _arrays(amounts))
    pin = "d" * 64 if case == "bad-pin" else sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(proof.aegis_max, "FROZEN", pin)
    return path


@pytest.mark.parametrize(("case", "expected"), [
    ("none", "NO"), ("main", "YES"), ("retiring", "YES"), ("ex-only", "UNKNOWN"),
    ("missing", "UNKNOWN"), ("bad-pin", "UNKNOWN"), ("bad-qty", "UNKNOWN"), ("alias", "UNKNOWN"),
])
def test_entitlement_requires_pinned_complete_historical_evidence(tmp_path, monkeypatch, case, expected):
    path = _ownership_snapshot(tmp_path, monkeypatch, case)
    assert rate._rate_ownership(path, "7") == expected
