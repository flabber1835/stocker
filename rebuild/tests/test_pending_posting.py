"""Sealed shadow openings and independent simulator evidence. No broker access."""

from datetime import datetime, time, timedelta, timezone
import json
from decimal import Decimal as D
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from psycopg.types.json import Jsonb
import pytest

from stocker_batch import execution, rc1_actions, rc1_daily, rc1_evidence, rc1_integrity, rc1_project, rc1_rehearsal
from stocker_batch import rc1_dividend_resolution as resolution, v3_feed, v3_pending, v3_posting
from stocker_batch import rc1_pending_prices
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar, decimal_text
from test_rc1_rehearsal_actions import rehearsal as rehearsal, restart
from test_v3_feed import CASH, DAY, ID, feed, listing
from test_adr_notices import archive, notice as component


def _seal(review, receipt=bytes(32)):
    stamp = datetime.combine(review.session, time(22), timezone.utc)
    ref = rc1_daily.review_reference(review, int(stamp.timestamp()), receipt, bytes(8))
    return review.model_copy(update={"reference": ref})


def _prices(day):
    previous = closing_calendar(day).previous_session(day).date()
    raw = rc1_pending_prices.Bar(o=400, h=400, l=400, c=400, v=1000000)
    adjusted = rc1_pending_prices.Bar(**dict.fromkeys("ohlc", D("399.653000")), v=1000000)
    return (rc1_pending_prices.Observation(session=str(previous), raw=raw, adjusted=adjusted),
            rc1_pending_prices.Observation(session=str(day), raw=raw, adjusted=raw))


def _group(day=DAY, sid="stock", item=None):
    item = item or listing(cusip="123456782")
    rows = [dict(CASH, foreign=True, cusip=item.cusip, symbol=item.ticker, ex_date=str(day),
                 record_date=str(day), id=str(UUID(int=i)), rate=D(rate), process_date=str(day),
                 payable_date=str(day + timedelta(days=10))) for i, rate in [(7, "0.057"), (8, "0.29")]]
    sources = tuple(v3_pending.Source(provider_id=r["id"], payable=r["payable_date"], rate=r["rate"],
                                      fingerprint=rc1_actions.fingerprint("cash_dividends", r)) for r in rows)
    proof = [[item.ticker, str(p.session), p.raw.model_dump(), p.adjusted.model_dump()] for p in _prices(day)]
    notice = v3_pending.Notice(security_id=sid, ex=day, asset_id=item.asset_id, cusip=item.cusip,
                                sources=sources, prices=rc1_actions.fingerprint("sip", proof), confirmed_price=True)
    return item, rows, notice


def _review(day, listings, **extra):
    if extra.get("pending"):
        extra["pending_prices"] = {n.security_id: _prices(day) for n in extra["pending"]}
    return v3_feed.DistributionReview(session=str(day), reference="review", listings=listings,
                                      unresolved=(), ordinary={}, **extra)


def test_only_exact_cash_group_passes_and_legacy_review_serialization_is_unchanged(tmp_path):
    item, rows, notice = _group()
    ordinary = _review(DAY, {"stock": item})
    assert ordinary.model_dump(mode="json").keys() == {"reference", "session", "listings", "ordinary", "unresolved"}
    manual = _review(DAY, ordinary.listings, pending=(notice,))
    review = _seal(manual)
    market = feed(cash_dividends=rows[::-1])
    assert v3_feed.reviewed(market, DAY, review) == ()
    with pytest.raises(PlanningRefused):
        v3_feed.observe(market, DAY, ordinary.listings, allow_groups=True)
    for changed in (manual, review.model_copy(update={"pending": (notice.model_copy(update={"prices": "b"*64}),)})):
        with pytest.raises(PlanningRefused):
            rc1_rehearsal.review_pin(tmp_path, changed, rc1_rehearsal.Settlement())
    other = dict(rows[1], id=str(UUID(int=9)))
    for data in (dict(cash_dividends=rows[:1]), dict(cash_dividends=rows + [other]),
                 dict(cash_dividends=rows + rows), dict(cash_dividends=rows, stock_dividends=[other]),
                 dict(cash_dividends=[rows[0], dict(rows[1], rate=D("0.290"))])):
        with pytest.raises(PlanningRefused):
            v3_feed.reviewed(feed(**data), DAY, review)


def _docs(notice):
    rows = []
    for i, term in enumerate(notice.sources, 1):
        for seq, status in enumerate(("Initial", "Final"), 1):
            row = component(str(i), seq, status)
            ex = str(notice.ex) + "T00:00:00.000Z"
            row.update(recordDate=ex, announcementDate=ex, paymentDate=str(term.payable)+"T00:00:00.000Z",
                       ratePerDr=float(term.rate), finalDivRatePerDr=float(term.rate),
                       withHoldingAmount=0, dividendFee=0)
            row["underlying"].update(recordDate=ex, paymentDate=ex, exchangeDate=ex)
            rows.append(row)
    stamp = str(notice.ex) + "T22:00:00+00:00"
    body = archive(*rows, stamp=stamp).body
    scope = dict(policy="depositary-usd-1", received=stamp, sha256=sha256(body).hexdigest(),
                 url=f"https://adr.api.wsod.com/jpmadr-public/v1/dr/dividends/{notice.cusip}?limit=250&offset=0&announcementFilter=full")
    approval = sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {notice.cusip: resolution.Witness(body=body.decode(), approval=approval, received=stamp)}


def _release(notice):
    return v3_pending.Release(security_id=notice.security_id, ex=notice.ex, known=notice.ex,
                              origin=notice.digest(), proof=_docs(notice)[notice.cusip].approval, per_share=notice.total())


def test_release_requires_one_open_right_and_exact_confirmed_gross():
    _, _, notice = _group()
    release = _release(notice)
    right = v3_pending.Right(notice=notice, shares="2")
    day = DAY + timedelta(days=1)
    book = SimpleNamespace(pending=(right,))

    def check(*events):
        v3_posting.check_releases(_seal(_review(day, {}, releases=events, witnesses=_docs(notice))), book)

    check(release)
    with pytest.raises(PlanningRefused):
        v3_posting.check_releases(_seal(_review(day, {}, releases=(release,))), book)
    with pytest.raises(PlanningRefused):
        check(release.model_copy(update=dict(proof="0"*64)))
    with pytest.raises(PlanningRefused):
        check(release, release)
    for change in (dict(security_id="other"), dict(ex=day), dict(known=day), dict(per_share=D("1")),
                   dict(origin="a" * 64)):
        with pytest.raises(PlanningRefused):
            check(release.model_copy(update=change))
    disputed = notice.model_copy(update={"confirmed_price": False})
    book.pending = (right.model_copy(update={"notice": disputed}),)
    with pytest.raises(PlanningRefused):
        check(_release(disputed))


def _capture(r, **extra):
    rc1_daily.capture_day(r.db, r.root, r.day, r.now(), clock=r.now)
    seal = sha256(rc1_daily.receipt_path(r.root, r.day).read_bytes()).digest()
    review = _seal(_review(r.day, r.directory, **extra), seal)
    r.review = review.model_dump(mode="json")
    return review


def test_native_simulator_is_distinct_from_missing_scheduled_journal(disposable_database):
    import psycopg

    with psycopg.connect(disposable_database) as db:
        assert not v3_posting._tagged_review(db, DAY, UUID(int=1))
        db.execute("CREATE SCHEMA IF NOT EXISTS stocker_rebuild")
        db.execute("CREATE TABLE stocker_rebuild.rc1_publication (session date)")
        with pytest.raises(PlanningRefused):
            v3_posting._tagged_review(db, DAY, UUID(int=1))
        db.execute("ALTER TABLE stocker_rebuild.rc1_publication RENAME TO rc1_rehearsal")
        with pytest.raises(PlanningRefused):
            v3_posting._tagged_review(db, DAY, UUID(int=1))


def test_pending_survives_interruption_rejects_tampering_and_never_credits_simulator(rehearsal, monkeypatch):
    r = rehearsal
    # Retain each fixture's original bars and rows when recovery rereads previous days.
    prices, groups = {}, {}
    r.fetch.side_effect = lambda root, src, day, *a, **kw: prices.setdefault(day, r.prices)
    monkeypatch.setattr(rc1_actions, "capture", lambda root, src, a, b: rc1_actions.Capture(
        *action_window(a, b), groups.setdefault(b, r.actions)))
    rc1_daily.capture_day(r.db, r.root, r.day, r.now(), clock=r.now)
    r.next()
    sid, raw = next((s, v) for s, v in r.directory.items() if rc1_evidence.valid_cusip(v["cusip"]))
    _, rows, notice = _group(r.day, sid, v3_feed.Listing.model_validate(raw))
    r.actions = {"cash_dividends": rows}
    review = _capture(r, pending=(notice,))
    shares, = r.db.execute("SELECT shares FROM stocker_sim.positions WHERE security_id=%s", (sid,)).fetchone()
    shadow = next(h["shares"] for h in r.plan["shadow_book"]["holdings"] if h["security_id"] == sid)
    with monkeypatch.context() as crash:
        crash.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"
    result = r.run()
    assert result["status"] == "projected" and r.run() == result
    r.plan = rc1_project.project(r.db, r.day, r.account)["plan"]
    assert r.plan["shadow_book"]["pending"] == [dict(notice=notice.model_dump(mode="json"), shares=shadow)]
    checked = restart(r)
    assert checked["status"] == "ready" and r.cash() == 0, checked
    with monkeypatch.context() as completed:
        completed.setattr(rc1_daily, "verify_day", Mock(side_effect=AssertionError("prior receipt retired")))
        rc1_daily.reviewed_day(r.db, r.root, r.day, review)
    events, evidence = r.db.execute("SELECT events, evidence FROM stocker_sim.opening_actions WHERE session=%s",
                                    (r.day,)).fetchone()
    assert events == [notice.model_dump(mode="json")] and evidence["terms"] == []
    assert evidence["pending_review"]["positions"] == {sid: decimal_text(shares)}
    assert r.db.execute("SELECT action_id FROM stocker_sim.action_ids ORDER BY action_id").fetchall() == [
        (s.provider_id,) for s in notice.sources]
    for fault in ("quantity", "registry", "claim", "review", "pin"):
        with r.db.transaction(force_rollback=True):
            if fault == "quantity":
                r.db.execute("""UPDATE stocker_sim.opening_actions SET evidence=jsonb_set(
                    evidence, '{pending_review,positions}', %s) WHERE session=%s""", (Jsonb({sid: "0"}), r.day))
            elif fault == "registry":
                r.db.execute("DELETE FROM stocker_sim.action_ids WHERE action_id=%s", (ID,))
            elif fault == "claim":
                r.db.execute("""INSERT INTO stocker_sim.claims (action_id,security_id,amount,payable)
                                 VALUES (%s,%s,1,%s)""", (ID, sid, r.day))
            elif fault == "review":
                altered = notice.model_copy(update={"prices": "b" * 64})
                forged = _seal(review.model_copy(update={"pending": (altered,)}),
                               rc1_daily.automatic_digest(review.reference))
                change = dict(events=[altered.model_dump(mode="json")],
                              distributions=forged.model_dump(mode="json", exclude={"listings"}))
                r.db.execute("""UPDATE stocker_sim.opening_actions SET events=%s, evidence=%s WHERE session=%s""",
                             (Jsonb(change["events"]), Jsonb(evidence | change), r.day))
            else:
                r.db.execute("UPDATE stocker_rebuild.rc1_rehearsal SET review=%s WHERE session=%s",
                             (bytes(32), r.day))
            with pytest.raises(PlanningRefused):
                rc1_integrity.verify_current(r.db)
    r.next()
    release = _release(notice)
    released = _capture(r, releases=(release,), witnesses=_docs(notice))
    seal = rc1_daily.automatic_digest(released.reference)
    early = rc1_daily.review_reference(released, int(r.now().timestamp()) - 1, seal, bytes(8))
    with pytest.raises(PlanningRefused):
        rc1_daily.reviewed_day(r.db, r.root, r.day, released.model_copy(update={"reference": early}))
    assert r.run()["reason"] == "RC1_ACTION_MISMATCH"
    assert not r.db.execute("SELECT 1 FROM stocker_sim.opening_actions WHERE session=%s", (r.day,)).fetchone()
    directory = r.root / "dividend-evidence"
    directory.mkdir(mode=0o700)
    proof = _docs(notice)[notice.cusip]
    index = directory / f"{r.day}.json"
    index.write_text(json.dumps({notice.cusip: proof.model_dump(exclude={"body"})}))
    index.chmod(0o600)
    response = directory / f"{proof.approval}.json"
    response.write_text(proof.body)
    response.chmod(0o600)

    def erase_release():
        with r.db.transaction(force_rollback=True):
            assert r.db.execute("""
                UPDATE stocker_sim.opening_actions SET events='[]',
                    evidence=jsonb_set(evidence-'pending_review' #- '{distributions,releases}'
                                      #- '{distributions,witnesses}', '{events}', '[]')
                WHERE session=%s
            """, (r.day,)).rowcount == 1
            with pytest.raises(PlanningRefused):
                rc1_integrity.verify_current(r.db)

            key, = r.db.execute("SELECT request_id FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                                (r.day,)).fetchone()
            with pytest.raises(PlanningRefused):
                v3_posting.require_prepared(r.db, key, r.plan)

    with monkeypatch.context() as crash:
        crash.setattr(execution, "run_simulated_open", Mock(return_value={"status": "unknown"}))
        assert r.run()["reason"] == "RC1_OPENING_UNRESOLVED"
    erase_release()
    index.rename(directory / "retired.json")
    result = r.run()
    assert result["status"] == "projected" and restart(r)["status"] == "ready"
    book = rc1_project.project(r.db, r.day, r.account)["plan"]["shadow_book"]
    assert "pending" not in book and D(book["claims"][0]["amount"]) == D(shadow) * notice.total()
    assert r.cash() == 0 and not r.db.execute("SELECT 1 FROM stocker_sim.claims").fetchone()
    erase_release()
