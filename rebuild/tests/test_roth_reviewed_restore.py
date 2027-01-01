"""A private comparison is insufficient until every cold reader can reconstruct the same close."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import gzip
from hashlib import sha256
import json
from types import SimpleNamespace as NS
from uuid import UUID

import pytest

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store
from aegis_backup import capture, database, envelope, recovery, roth_guest
from aegis_capture import replay
from aegis_ira import projection, sizing
from aegis_roth import advance
from deploy import aegis_cold_journal as cold
from stocker_batch import aegis_journal as log, aegis_reviewed as reviewed, rc1_actions, testudo_evidence
from stocker_batch.postgres import canonical_json
from stocker_batch.v3_actions import Claim
from stocker_batch.v3_entries import Holding
from test_aegis_actions import OTHER
from test_aegis_amendments import CASH, SOURCE, _capture, _cash
from test_aegis_archive_replay import TOOLS
from test_roth_rate import _ownership_snapshot
import test_roth_rate_rollover as sample


PRIOR, DEC, MON = sample.PRIOR, sample.DEC, sample.MON
TUE = MON + timedelta(days=1)
FIRST = sample.closing_calendar(PRIOR).previous_session(PRIOR).date()
CLAIM = Claim(security_id="S1", amount="1.25", kind="dividend", source=SOURCE, remaining=1)
CONTEXT = b'{"schema":"aegis-context/5"}'


def _seed(monkeypatch):
    # The frozen ownership reader requires a numeric id. The second listing has a
    # separately accrued right in one helper, unrelated to the 20 invested names.
    assets, terms = sample._assets, sample._terms

    def universe():
        rows = assets()
        rows[str(UUID(int=1))]["sid"] = "7"
        return rows

    def actions(day, amount):
        other = _cash(41, "2026-12-08", str(MON), symbol="T1", cusip=OTHER, special=day > PRIOR)
        return _capture(day, [*terms(day, amount).groups[CASH], other])

    monkeypatch.setattr(sample, "PRIOR", FIRST)
    monkeypatch.setattr(sample, "_assets", universe)
    monkeypatch.setattr(sample, "_terms", actions)
    tip, controller = sample._seed()
    books = tip.state["books"]
    voter = max(key for key in books if key != log.books.MAIN)
    helper = books[voter].book
    credited = helper.model_copy(update=dict(initialized=True, formation_started=True, claims=(CLAIM,),
                                             cash=helper.cash - CLAIM.amount))
    books[voter] = books[voter].model_copy(update=dict(book=credited))
    tip.state["delayed"] = {SOURCE: str(MON)}
    lots = tuple(Holding(slot=i - 2, security_id=f"S{i}", issuer_id=f"I{i}", shares=14,
                         entry_signal=160 + i, peak=165 + i, reviewed=False, age=15) for i in range(2, 22))
    value = sum(Decimal(str(tip.state["prices"][lot.security_id])) * lot.shares for lot in lots)
    main = books[log.books.MAIN]
    invested = main.book.model_copy(update=dict(initialized=True, formation_started=True,
                                                 holdings=lots, cash=main.book.cash - value))
    books[log.books.MAIN] = main.model_copy(update=dict(book=invested))
    log.books.validate(tip.state, controller)
    return tip.state, controller, voter


def _epoch(root, monkeypatch):
    frozen = _ownership_snapshot(root, monkeypatch).read_bytes()
    state, controller, voter = _seed(monkeypatch)
    seed = gzip.compress(log.serialize(state), mtime=0)
    actions = json.dumps(dict(session=str(FIRST), groups=sample._terms(FIRST, "1").groups),
                         default=rc1_actions._encode).encode()
    daily = cold.daily
    anchor = log.digest(log.encode([log.VERSION, log.digest(frozen), log.digest(seed), log.digest(actions)]))
    files = {"seed.json.gz": seed, "initial-actions.json": actions, "snapshot.zip": frozen, "identifiers.json": b"{}"}
    inputs, shared = root / "inputs", root / "epoch"
    for folder in inputs, inputs / "context", shared:
        folder.mkdir(mode=0o700)
    store.role(shared, "shared", initialize=True)
    for name, body in files.items():
        log.write(inputs / name, body)
    monkeypatch.setattr(capture, "BOUNDARY", {name: (None, log.digest(body)) for name, body in files.items()})
    monkeypatch.setattr(capture, "BIN", TOOLS)
    monkeypatch.setattr(archive, "_reserve", lambda *a: None)
    monkeypatch.setattr(cold.pins, "_ANCHOR", anchor)
    monkeypatch.setattr(daily, "FIRST", FIRST)
    initial = sample.am.Reading(FIRST, PRIOR, 60, 0, False, False, False, 1., 1., 1., 0.)
    monkeypatch.setattr(daily.aegis_max, "checked", lambda _: (deepcopy(controller), initial))
    monkeypatch.setattr(daily.aegis_context, "acquire", lambda *a: pytest.fail("no provider"))
    # Include Dec 30 as a native day, not the epoch. The historical review
    # independently opens its archived frame and its reconstructed checkpoint.
    with recovery._scratch() as work:
        with database._cluster(work, TOOLS) as (socket, owner):
            name = database.DATABASES["shadow"]
            with database._connect(socket, name, owner, readonly=False) as db, db.transaction():
                testudo_evidence.initialize(db)
                db.execute(f"GRANT USAGE ON SCHEMA testudo_evidence TO {database.READER}")
                db.execute(f"GRANT SELECT ON testudo_evidence.days TO {database.READER}")
            with database._connect(socket, name, database.READER) as reader:
                tip, _ = cold.build(work / "replay", reader, inputs / "snapshot.zip",
                                    seed, actions, inputs / "context", FIRST)
                pins = dict(close=str(FIRST), lineage=tip.lineage)
                key = archive._publish(work, inputs, shared, pins, reader)
        receipt = archive._market_result(work, tip, key)
        store._record(commit.path(shared, key), canonical_json(receipt))
    return shared, dict(pins, shared_sha256=key), voter


def _frames(root, monkeypatch):
    # Substitute only the synthetic market encoding, keeping real SQL reads,
    # archive framing, ownership checks, journal reconstruction and decisions.
    records, frames = {}, {}
    for day in (PRIOR, DEC, MON, TUE):
        obs = records[day] = sample._obs(day, "1" if day == PRIOR else "0.832")
        obs.receipt.captured_at = sample.closing_calendar(day).session_close(day).to_pydatetime() + timedelta(hours=1)
        bill = UUID(int=3333)
        obs.catalog.entries[bill] = NS(asset=NS(asset_id=bill, ticker="BIL"), since=FIRST,
                                       decision=NS(status="excluded", composite="co", share_class="cl", broad="ETF"))
        obs.prices.equities["BIL"] = NS(bars=(NS(session=day, volume=500., raw_close=Decimal(90)),))
        folder = frames[day] = root / ("day" if day == DEC else str(day))
        folder.mkdir(mode=0o700)
        log.write(folder / "day.json", canonical_json(dict(session=str(day), receipt_sha256=obs.receipt_sha256,
                                                          digest=obs.digest)))
        log.write(folder / "observation.gz", gzip.compress(str(day).encode(), mtime=0))
        log.write(folder / "context.json", CONTEXT)

    def decode(day, receipt, digest, body):
        obs = records[day]
        assert (receipt, digest, body) == (obs.receipt_sha256, obs.digest, str(day).encode())
        return deepcopy(obs)

    def check(day, receipt, digest, packed, context):
        assert context == CONTEXT and packed == gzip.compress(str(day).encode(), mtime=0)
        decode(day, receipt, digest, gzip.decompress(packed))

    monkeypatch.setattr(archive_days, "_check", check)
    monkeypatch.setattr(testudo_evidence, "_decode", decode)
    monkeypatch.setattr(cold.daily.aegis_context, "decode", lambda _, d, obs: sample._decode(str(d).encode(), d, obs))
    return frames


def _copy(source, pins, target):
    target.mkdir(mode=0o700)
    store.role(target, "shared", initialize=True)
    digest = pins["shared_sha256"]
    frames, days = commit.references(source, digest, pins["lineage"])
    commit.copy_frames(source, target, frames, days)
    store._record(commit.path(target, digest), log.read(commit.path(source, digest)))
    return target


def _wrong_roster(source, pins, target):
    shared = _copy(source, pins, target)
    digest = pins["shared_sha256"]
    receipt = commit.select(shared, digest, pins["lineage"])
    assert receipt["books"] == 64 and roth_guest._shared(shared, pins) == dict(receipt, status="retained")
    # Alter only the copied canonical receipt. It remains selectable by its manifest and lineage.
    wrong = dict(receipt, books=63)
    log.write(commit.path(shared, digest), canonical_json(wrong), cache=True)
    assert commit.select(shared, digest, pins["lineage"]) == wrong
    with pytest.raises(ValueError):
        roth_guest._shared(shared, pins)


def _private_review(home, shared, pins, frame, monkeypatch):
    audit, copies = replay._audit, []

    def observe(*args):
        pair = audit(*args)
        copies.append(pair)
        return pair

    before = {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    digest = envelope.frame_digest(frame)
    with monkeypatch.context() as patch:
        patch.setattr(replay, "_audit", observe)
        assert replay.rehearse(shared, pins, frame, home, digest) == "R548.TWO.63.60"
    assert len(copies) == 2 and copies[0] == copies[1]
    assert before == {p.name: log.digest(p.read_bytes()) for p in shared.iterdir()}
    assert digest == envelope.frame_digest(frame) and reviewed.CLOSES == ()
    entry, _ = copies[0]
    event = json.loads(entry)
    audit_rows = event["action_reviews"]
    assert [row["rule"] for row in audit_rows] == ["unowned-rate", "foreign-special"]
    return reviewed.Close(day=DEC, previous=pins["lineage"], receipt=event["receipt"], observation=event["observation"],
                          supplement=event["supplement"], reviews=log.digest(log.encode(audit_rows)),
                          lineage=log.digest(entry))


def _wrong_detached_reader(shared, pins, frame, monkeypatch):
    original, seen = archive._rebuild, []

    def older(root, folder, digest, *args):
        seen.append(digest)
        if digest == pins["shared_sha256"]:
            return original(root, folder, digest, *args)
        with monkeypatch.context() as patch:
            patch.setattr(reviewed, "CLOSES", ())
            return original(root, folder, digest, *args)

    with monkeypatch.context() as patch:
        patch.setattr(archive, "_rebuild", older)
        with pytest.raises(sample.PlanningRefused) as error:
            advance.advance(shared, pins, frame, MON)
    assert error.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    assert len(seen) == 2 and seen[0] == pins["shared_sha256"] != seen[1]
    assert list(shared.glob("*.verified.json")) == [commit.path(shared, seen[0])]


def test_reviewed_close_detached_restore_and_january_projection(tmp_path, monkeypatch):
    if not (TOOLS / "initdb").exists():
        pytest.skip("PostgreSQL 16 tools unavailable")
    tmp_path.chmod(0o700)
    shared, pins, voter = _epoch(tmp_path, monkeypatch)
    home = tmp_path / "private"
    home.mkdir(mode=0o700)
    log.write(home / "HOLD", archive.HOLD)
    frames = _frames(home, monkeypatch)
    now = sample.closing_calendar(DEC).session_close(DEC).to_pydatetime() + timedelta(hours=1)
    monkeypatch.setattr(cold.daily.aegis_context, "_clock", lambda: now)
    previous = advance.advance(shared, pins, frames[PRIOR], PRIOR)
    pins = {k: previous[k] for k in pins}
    shared = _copy(shared, pins, home / "shared")
    approved = _private_review(home, shared, pins, frames[DEC], monkeypatch)
    # The prior status has no hashes. Independently repeat the trial, without
    # the test observer, then compare its output to the ordinary released path.
    prior_shared = pins["shared_sha256"]
    frame_digest = envelope.frame_digest(frames[DEC])
    evidence = replay.witness(shared, pins, frames[DEC], home, frame_digest, expected="R548.TWO.63.60")
    assert reviewed.CLOSES == () and not (shared / f"{DEC}.sha256").exists()
    with pytest.raises(sample.PlanningRefused) as error:
        advance.advance(shared, pins, frames[DEC], DEC)
    assert error.value.reason == "TESTUDO_PRIOR_ACTION_CONFLICT"
    assert list(shared.glob("*.verified.json")) == [commit.path(shared, pins["shared_sha256"])]

    monkeypatch.setattr(reviewed, "CLOSES", (approved,))
    settle, paid = log.books.delayed_settlement, []
    build, rebuilt = cold.build, []

    def observe(book, market, *args, **kwargs):
        result = settle(book, market, *args, **kwargs)
        credit = result.open_credit + result.close_credit
        if market.session >= MON and (CLAIM in book.claims or credit):
            assert market.session == MON and CLAIM in book.claims and CLAIM not in result.claims
            paid.append(credit)
        return result

    def counted_build(*args, **kwargs):
        # Each independent reconstruction through Monday must pay once, even on a Tuesday restart.
        start = len(paid)
        tip, controller = build(*args, **kwargs)
        assert paid[start:] == ([CLAIM.amount] if tip.reading.session >= MON else [])
        rebuilt.append(tip.reading.session)
        return tip, controller

    monkeypatch.setattr(log.books, "delayed_settlement", observe)
    monkeypatch.setattr(cold, "build", counted_build)
    for prior, day, count, following in [(PRIOR, DEC, 63, MON), (DEC, MON, 64, TUE),
                                         (MON, TUE, 64, TUE + timedelta(days=1))]:
        now = sample.closing_calendar(day).session_close(day).to_pydatetime() + timedelta(hours=1)
        assert pins["close"] == str(prior)
        if day == MON:
            _wrong_detached_reader(_copy(shared, pins, tmp_path / "mixed"), pins, frames[MON], monkeypatch)
        if day == TUE:
            _wrong_roster(shared, pins, tmp_path / "wrong-count")
        paid.clear()
        rebuilt.clear()
        predecessor = pins["lineage"]
        receipt = advance.advance(shared, pins, frames[day], day)
        assert receipt["close"] == str(day) and receipt["books"] == count and receipt["voters"] == 60
        assert receipt["recovery_hold"] and not receipt["trading_enabled"]
        pins = {k: receipt[k] for k in pins}
        shared = _copy(shared, pins, tmp_path / str(day))
        assert roth_guest._shared(shared, pins) == dict(receipt, status="retained")
        model = projection.project(shared, pins)
        assert all(model[k] == v for k, v in pins.items()) and model["next"] == str(following)
        assert not model["blocked"] and len(model["portfolio"]["book"]["holdings"]) == 20
        if day == DEC:
            assert not paid and pins["lineage"] == approved.lineage
            assert sizing.rehearse(model, Decimal("125000.00"))["funding"] == "illustrated"
        elif day == MON:
            assert paid == [CLAIM.amount] * 3  # candidate, detached restore and fresh projection
        else:
            assert paid == [CLAIM.amount] * 4  # also the Monday predecessor
        retained = tmp_path / f"restore-{day}"
        archive.restore(shared, pins["shared_sha256"], pins["lineage"], retain=retained)
        assert rebuilt == [prior, day, day, day, day]
        latest = log.read(retained / "replay/latest.gz")
        assert latest[:64] == pins["lineage"].encode()
        if day == DEC:
            entry = (retained / f"replay/history/{DEC}.json").read_bytes()
            rows = json.loads(entry)["action_reviews"]
            assert [r["rule"] for r in rows] == ["unowned-rate", "foreign-special"]
            ordered = json.dumps(rows, separators=(",", ":"), allow_nan=False).encode()
            native = json.loads((frames[DEC] / "day.json").read_bytes())
            assert evidence == canonical_json(dict(
                format="aegis-held-review/1", close=str(DEC), result="R548.TWO.63.60", admitted=False,
                held=True, trading=False, books=63, voters=60, prior_shared=prior_shared, previous=predecessor,
                frame=frame_digest, observation=native["digest"], receipt=native["receipt_sha256"],
                supplement=sha256((frames[DEC] / "context.json").read_bytes()).hexdigest(),
                reviews=sha256(ordered).hexdigest(), lineage=sha256(entry).hexdigest(),
                shared_sha256=envelope.frame_digest(retained / "manifest")))
        state = log.unpack(latest[64:])
        assert state["session"] == str(day) and len(state["books"]) == count
        assert state["books"][voter].book.claims == ((CLAIM,) if day == DEC else ())
        assert state["delayed"] == ({SOURCE: str(MON)} if day == DEC else {})
        row = json.loads(log.read(retained / f"replay/history/{day}.json"))
        assert row["previous"] == predecessor and len(row["ballot"]) == 60
        if day >= MON:
            assert "action_reviews" not in row
        if day == MON:
            assert len(state["books"][str(MON)].book.entries) == 20
        if day == TUE:
            assert len(state["books"][str(MON)].book.holdings) == 20
