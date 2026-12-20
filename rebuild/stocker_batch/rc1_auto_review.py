"""Review sealed RC1 observations, with provider access only on the session date."""

from datetime import date, timedelta, timezone
from fractions import Fraction
import os
from pathlib import Path
from uuid import UUID

from . import figi, postgres, rc1_actions, rc1_collect, rc1_daily, rc1_evidence
from . import rc1_action_versions, rc1_dividend_approvals
from . import rc1_event_parser, rc1_review_evidence as observations
from .wealth_v3 import Book
from . import rc1_formation_dividends as dividends
from . import rc1_pending_prices, rc1_rehearsal, rc1_restart, sentinel_checkpoints, v3_cycle, v3_feed
from .alpaca_data import MarketData, action_window
from .alpaca_paper import PAPER_ORIGIN
from .planning import PlanningRefused, closing_calendar
from .v3_allocation import BILL


def _required():
    return PlanningRefused("RC1_AUTO_REVIEW_REQUIRED", "Check the original listings and distribution evidence")


def _cash(source, symbols, first, last):
    # MarketData.get refuses incomplete pages. A partial response is never a quiet day.
    params = observations.query(symbols, first, last)
    groups = source.get(rc1_actions.PATH, params).get("corporate_actions")
    if not isinstance(groups, dict) or not all(isinstance(rows, list) for rows in groups.values()):
        raise _required()
    rc1_actions.check_families(groups)
    rc1_actions._validate(groups, first, last, set())
    if (any(rows for kind, rows in groups.items() if kind != "cash_dividends")
            or any(row.get("symbol") not in symbols for row in groups.get("cash_dividends", []))):
        raise _required()
    return groups.get("cash_dividends", [])


def _approval(sid, key, ticker, previous, today):
    entry = today.entries.get(key)
    if (not entry or previous.entries.get(key) != entry or entry.asset.ticker != ticker
            or entry.asset.asset_id != key or not entry.since or entry.since > previous.session):
        raise _required()
    decision = entry.decision
    if (not decision or not decision.composite or not decision.share_class or not decision.broad
            or decision.status != ("excluded" if sid == BILL else "eligible")
            or sid != BILL and figi.TYPES.get(decision.kind) != decision.broad):
        raise _required()
    return entry


def _listings(source, plan, held_bill, previous, today, reviewed):
    book = plan["shadow_book"]
    issuers = {lot["security_id"]: lot["issuer_id"] for lot in book["entries"] + book["holdings"]}
    tickers = plan["action_tickers"].copy()
    if issuers.keys() != tickers.keys() or BILL in issuers:
        raise _required()
    if held_bill:
        issuers[BILL], tickers[BILL] = reviewed[BILL].issuer_id, BILL
    if not tickers or len(set(tickers.values())) != len(tickers):
        raise _required()
    new = tickers.keys() - reviewed.keys()
    if not new <= {lot["security_id"] for lot in book["entries"]}:
        raise _required()
    known = {}
    if new:
        end = previous.session
        start = end - timedelta(days=300)
        rows = _cash(source, {tickers[sid] for sid in new}, start, end)
        days = list(closing_calendar(end).sessions_in_range(start, end).date)
        known, conflicts = rc1_evidence.dividend_ids(rows, days, end)
        if conflicts:
            raise _required()
    listings = {}
    for sid, ticker in sorted(tickers.items()):
        old = reviewed.get(sid)
        key = old.asset_id if old else UUID(sid)
        entry = _approval(sid, key, ticker, previous, today)
        if old:
            if (old.session != previous.session or old.ticker != ticker or old.issuer_id != issuers[sid]):
                raise _required()
            code = old.cusip
        else:
            if ticker not in known or known[ticker][1] < entry.since:
                raise _required()
            code = known[ticker][0]
        if not rc1_evidence.valid_cusip(code):
            raise _required()
        record = source._get_json(PAPER_ORIGIN, "/v2/assets/" + code, {})
        if not rc1_evidence.matches(record, entry.asset, code):
            raise _required()
        listings[sid] = v3_feed.Listing(session=str(today.session), asset_id=key, ticker=ticker,
                                        issuer_id=issuers[sid], cusip=code)
    return listings


def _scoped(capture, names):
    rc1_actions.check_families(capture.groups)
    codes = set(names.values())
    for kind, rows in capture.groups.items():
        for row in rows:
            if not rc1_actions.overlaps(kind, row, names.keys(), codes):
                continue
            if (kind != "cash_dividends" or row.get("stock_movements") or row.get("symbol") not in names
                    or names[row["symbol"]] != row.get("cusip")):
                raise _required()
            yield row


def _pending(day, listings, catalog, sealed):
    """Classify complete groups. The independent provider comparison still covers every row."""
    if catalog.session != day:
        raise _required()
    by_symbol = {item.ticker: sid for sid, item in listings.items() if sid != BILL}
    groups = {}
    for row in sealed.groups.get("cash_dividends", ()):
        sid = by_symbol.get(row.get("symbol"))
        if sid is not None and row.get("ex_date") == str(day):
            groups.setdefault(sid, []).append(("cash_dividends", row, True))
    pending = {}
    for sid, records in groups.items():
        item = listings[sid]
        group = rc1_event_parser.parse(sid, day, item, records)
        if group.pending(catalog.entries[item.asset_id].decision):
            pending[sid] = group.rows
    return pending


def _actions(source, day, listings, prior, sealed, *, pending=None):
    names = {item.ticker: item.cusip for item in listings.values()}
    first, last = action_window(day, day)
    rows = _cash(source, names, first, last)

    def records(items, *, historical=False):
        return {rc1_actions.fingerprint("cash", row) for row in items
                if not historical or (row["process_date"] >= str(first) and row["ex_date"] < str(day))}

    previous = closing_calendar(day).previous_session(day).date()
    earlier = list(_scoped(prior, names))
    scheduled = records(row for row in earlier if row["ex_date"] == str(day))
    if (any(str(previous) < row["ex_date"] < str(day) for row in rows)
            or not scheduled <= records(rows)
            or records(rows) != records(_scoped(sealed, names))
            or records(rows, historical=True) != records(earlier, historical=True)):
        raise _required()
    # Separate only exact rows after matching the complete responses and prior evidence.
    if pending:
        deferred = records(row for group in pending.values() for row in group)
        if not deferred <= records(rows):
            raise _required()
        rows = [row for row in rows if rc1_actions.fingerprint("cash", row) not in deferred]
    fresh = rc1_actions.Capture(first, last, {"cash_dividends": rows})
    evidence = v3_feed.observe(fresh, day, listings, allow_groups=True)
    return v3_feed.ordinary_terms(evidence)


def _prices(source, listings, ordinary, before, after, *, pending=None):
    names = {item.ticker for item in listings.values()}
    days = [before.sessions[-1], after.sessions[-1]]
    calendar = closing_calendar(days[-1])
    if pending and (not pending.keys() <= listings.keys() or not pending.keys().isdisjoint(ordinary)
                    or calendar.previous_session(days[-1]).date() != days[0]):
        raise _required()
    close = calendar.session_close(days[-1]).to_pydatetime()
    raw = source.historical_rows(names, days, "raw", close)
    adjusted = source.historical_rows(names, days, "dividend", close)
    proof, notices, pending_prices = [], [], {}
    for sid, item in listings.items():
        ticker = item.ticker
        group = pending.get(sid) if pending else None
        if group:
            pair = rc1_pending_prices.capture(ticker, days, raw, adjusted)
            pending_prices[sid] = pair
            notices.append(rc1_pending_prices.notice(sid, item, group, pair, before, after))
            proof.extend([ticker, str(d), raw[ticker][d], adjusted[ticker][d]] for d in days)
            continue
        scales = []
        for day, prices in zip(days, (before, after), strict=True):
            bar, changed = raw.get(ticker, {}).get(day), adjusted.get(ticker, {}).get(day)
            scales.append(rc1_pending_prices.scale(prices, ticker, day, bar, changed, invalid=_required))
            if sid not in ordinary and any(bar[k] != changed[k] for k in "ohlc"):
                raise _required()
            proof.append([ticker, str(day), bar, changed])
        if sid in ordinary:
            terms = ordinary[sid]
            previous = raw[ticker][days[0]]["c"]
            if isinstance(terms, tuple):
                rates = [Fraction(term.per_share) for term in terms]
                dividends.confirm_gross(previous, sum(rates), *scales, minimum=min(rates))
            else:
                dividends.confirm_gross(previous, terms.per_share, *scales)
    digest = rc1_actions.fingerprint("sip", proof)
    return digest if pending is None else (digest, tuple(notices), pending_prices)


def _completed(root, review, settlement, recorded, account, digest, marks, confirmation, evidence):
    if recorded == rc1_rehearsal.review_pin(root, review, settlement):
        return
    # Only completed ordinary reviews can move, never an unfinished opening.
    if (marks != {} or confirmation is not None
            or not rc1_restart.matches_ordinary_review(review, settlement, account, digest, evidence)):
        raise _required()


def _inputs(db, root, previous, day, now, saved=None):
    prior, settlement = rc1_restart._review(root, previous)
    row = db.execute("""
        SELECT p.request_id, p.plan_digest, r.input_digest, r.request_id, r.review, r.account, r.plan_digest,
               r.leader_marks, r.leader_confirmation, a.evidence
        FROM stocker_rebuild.rc1_publication p JOIN stocker_rebuild.rc1_rehearsal r USING (session)
        JOIN stocker_sim.opening_actions a ON (a.session, a.plan_request_id) = (r.session, r.request_id)
        WHERE p.session=%s AND r.account=p.account
          AND NOT EXISTS (SELECT 1 FROM stocker_rebuild.rc1_rehearsal WHERE session>%s)
    """, (previous, previous)).fetchone()
    if not row or not row[2]:
        raise _required()
    _completed(root, prior, settlement, *row[4:])
    plan = v3_cycle.approved(db, day, *row[:2])
    if plan.get("action_parent") != row[3]:
        raise _required()
    held_bill = bool(db.execute("SELECT 1 FROM stocker_sim.positions WHERE security_id=%s AND shares>0",
                                (BILL,)).fetchone())
    before, prior_seal = rc1_daily.verified_receipt(db, root, previous, expected=row[2], now=now if saved else None)
    rc1_rehearsal.reviewed_actions(before[1], previous, prior, settlement)
    after, seal = rc1_daily.verified_receipt(db, root, day, now=now)
    rc1_action_versions.verify(db, day, after[1], prior=before[1])
    if saved and (row[5] != saved.account or saved.previous_receipt != prior_seal.hex() or saved.receipt != seal.hex()):
        raise _required()
    catalogs = tuple(rc1_collect.inventory(db, d)[0] for d in (previous, day))
    if held_bill and BILL not in prior.listings:
        raise PlanningRefused("RC1_BILL_REVIEW_REQUIRED", "Review the newly held BIL listing")
    return (plan, held_bill, *catalogs, prior.listings), before, after, row[1], seal


def _existing(db, root, day):
    review, _ = rc1_restart._review(root, day)
    if rc1_daily.automatic_digest(review.reference) is not None:
        rc1_daily.reviewed_day(db, root, day, review)
    return "existing"


def _retain(db, root, account, last, previous, day, start, clock, source_factory):
    """The old listing set scopes observation only. No plan is inferred."""
    if os.path.lexists(observations.path(root, day)):
        record, _ = observations.read(root, day)
        if record.account != account or record.observed > start:
            raise _required()
        return
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        sentinel_checkpoints.lock_offline(db)
        review, settlement = rc1_restart._review(root, last)
        row = db.execute("""
            SELECT r.review, r.account, r.plan_digest, r.leader_marks, r.leader_confirmation, a.evidence
            FROM stocker_rebuild.rc1_publication p
            JOIN stocker_rebuild.rc1_rehearsal r USING (session, account)
            JOIN stocker_sim.opening_actions a ON (a.session, a.plan_request_id) = (r.session, r.request_id)
            WHERE p.session=%s AND p.account=%s
              AND NOT EXISTS (SELECT 1 FROM stocker_rebuild.rc1_rehearsal WHERE session >= %s)
        """, (last, account, day)).fetchone()
        if row is None:
            raise _required()
        _completed(root, review, settlement, *row)
        _, prior_seal = rc1_daily.verified_receipt(db, root, previous, now=start)
        _, seal = rc1_daily.verified_receipt(db, root, day, now=start)
        before, today = (rc1_collect.inventory(db, d)[0] for d in (previous, day))
        listings = {}
        for sid, item in review.listings.items():
            _approval(sid, item.asset_id, item.ticker, before, today)
            listings[sid] = item.model_copy(update={"session": day})
    observations.collect(root, day, account, listings, today, prior_seal, seal, source_factory(),
                         start=start, clock=clock)


def publish(db, root: Path, day: date, account: UUID, *, clock, source_factory=MarketData):
    """Use an autocommit planning connection. Never hold a database lock during network reads."""
    path = root / "reviews" / f"{day}.json"
    if root.resolve() != root or path.parent.is_symlink() or path.is_symlink():
        raise _required()
    if os.path.lexists(path):
        return _existing(db, root, day)
    now = clock()
    rc1_daily._ready(day, now)
    if not os.path.lexists(rc1_daily.receipt_path(root, day)):
        raise PlanningRefused("RC1_DISTRIBUTION_REVIEW_REQUIRED", "Wait for today's sealed collection")
    calendar = closing_calendar(day)
    previous = calendar.previous_session(day).date()
    last, _, verified = rc1_restart._verified(db, account, previous, calendar)
    if len(verified.publications) == 1:
        rc1_daily.verify_day(db, root, day, now=now)
        raise PlanningRefused("RC1_SEED_REVIEW_REQUIRED", "Review the first opening after the seed")
    if last != previous:
        _retain(db, root, account, last, previous, day, now, clock, source_factory)
        raise PlanningRefused("RC1_REVIEW_EVIDENCE_SAVED", "Advance the preceding close before review")
    if os.path.lexists(observations.path(root, day)):
        return finish_saved(db, root, day, account, now, clock=clock)
    return _decide(db, root, day, now, clock, source_factory)


def finish_saved(db, root, day, account, now, *, clock):
    """Called only after the preceding publication has been verified. No online fallback."""
    saved, digest = observations.read(root, day)
    if saved.account != account or saved.observed > now:
        raise _required()
    return _decide(db, root, day, now, clock, None, saved=saved, evidence=digest)


def _decide(db, root, day, now, clock, source_factory, *, saved=None, evidence=None):
    path = root / "reviews" / f"{day}.json"
    if path.resolve() != path:
        raise _required()
    previous = closing_calendar(day).previous_session(day).date()
    cutoff = saved.observed if saved else now
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        sentinel_checkpoints.lock_offline(db)
        scope, before, after, digest, seal = _inputs(db, root, previous, day, cutoff, saved)
    source = saved if saved else source_factory()
    listings = _listings(source, *scope)
    if saved and saved.listings != listings:
        raise _required()
    pending = _pending(day, listings, scope[3], after[1])
    ordinary = _actions(source, day, listings, before[1], after[1], pending=pending)
    prices, notices, pending_prices = _prices(source, listings, ordinary, before[0], after[0], pending=pending)
    proof = rc1_actions.fingerprint("rc1-review-1", [digest, prices, rc1_collect.input_digest(*before).hex(),
                                                    rc1_collect.input_digest(*after).hex()])
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        sentinel_checkpoints.lock_offline(db)
        if _inputs(db, root, previous, day, cutoff, saved) != (scope, before, after, digest, seal):
            raise _required()
        stamp = clock()
        if stamp < now:
            raise _required()
        deferred = None
        if saved:
            if (observations.read(root, day)[1] != evidence
                    or os.path.lexists(root / "dividend-evidence" / f"{day}.json")):
                raise _required()
            deferred = v3_feed.DeferredReview(evidence_sha256=evidence, decided_at=stamp.astimezone(timezone.utc))
            stamp = saved.observed
            releases, witnesses = (), {}
        else:
            rc1_daily._ready(day, stamp)
            rights = Book.model_validate(scope[0]["shadow_book"]).pending
            releases, witnesses = rc1_dividend_approvals.releases(root, day, rights, int(stamp.timestamp()))
        review = v3_feed.DistributionReview(reference="pending", session=str(day),
                                            listings=listings, ordinary=ordinary, unresolved=(), pending=notices,
                                            releases=releases, witnesses=witnesses, pending_prices=pending_prices,
                                            deferred=deferred)
        reference = rc1_daily.review_reference(review, int(stamp.timestamp()), seal, bytes.fromhex(proof)[:8])
        review = review.model_copy(update={"reference": reference})
        v3_feed.reviewed(after[1], day, review)
        try:
            rc1_daily._publish(root, path, postgres.canonical_json(review.model_dump(mode="json")))
        except FileExistsError:
            return _existing(db, root, day)
    return "published"
