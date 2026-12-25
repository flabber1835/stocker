"""Assess and advance an existing RC1 simulator from sealed local observations only."""

from datetime import date, datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
from typing import NamedTuple
from uuid import UUID

import psycopg

from . import postgres, rc1_collect, rc1_daily, rc1_integrity, rc1_qualify, rc1_rehearsal, rc1_report
from . import sentinel_checkpoints as journal, v3_cycle, v3_posting
from .v3_allocation import BILL
from .alpaca_data import SIP_DELAY
from .planning import PlanningRefused, closing_calendar


def _invalid():
    return PlanningRefused("RC1_RESTART_CONFLICT", "Verify the original contiguous shadow journal")


def _history(db, publications, account, calendar, *, predecessor=(None, None)):
    for day, owner, mark, key, digest, seed, checkpoint, staged, staged_digest, parent, prior_digest, _ in publications:
        opening = calendar.next_session(day).date()
        # approved checks the canonical plan digest, frozen request hash and checkpoint link.
        plan = v3_cycle.approved(db, opening, key, digest)
        if (owner != account or day != mark or plan["action_account"] != str(account)
                or plan["source"] != "historical" or plan["close_session"] != str(day)
                or plan["sentinel_checkpoint_id"] != checkpoint
                or (seed is not None) != (predecessor[0] is None)
                or plan.get("action_parent") != predecessor[0]
                or (staged, staged_digest) != predecessor or (parent, prior_digest) != predecessor):
            raise _invalid()
        predecessor = (key, digest)


class _Versions(NamedTuple):
    publications: tuple[tuple[date, str], ...] = ()
    checkpoints: tuple[tuple[date, str], ...] = ()
    rehearsals: tuple[tuple[date, str], ...] = ()


def _checkpoints(db, prefix):
    # Formation can write many checkpoints before the first published close.
    previous = tail = None
    versions = []
    with db.transaction(), db.cursor(name="rc1_checkpoints") as cursor:
        cursor.itersize = 32
        cursor.execute(f"""
            SELECT session, checkpoint_id, previous_id, payload, ROW(xmin, ctid)::text
            FROM {journal.TABLE} ORDER BY session
        """)
        for day, key, parent, payload, version in cursor:
            if parent != previous or tail is not None and tail != day:
                raise _invalid()
            tail = journal._restore(day, key, parent, payload).decision.next_open
            previous = key
            versions.append((day, version))
    if prefix and tuple(versions[:-1]) != prefix:
        raise _invalid()
    return tail, tuple(versions)


def _verified(db, account, through, calendar, *, prefix=_Versions(), final=False, expected_publication=None):
    """Return the verified head, outstanding sessions and row versions for this replay only."""
    skip = len(prefix.publications) if not final else 0
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        journal.lock_offline(db)
        # Only skip decoding old snapshots if the entire locked prefix still matches below.
        publications = db.execute(f"""
            SELECT p.session, p.account, e.session, p.request_id, p.plan_digest, p.seed, j.checkpoint_id,
                   r.request_id, r.plan_digest, frozen.prior_request_id, frozen.prior_digest,
                   ROW(p.xmin, p.ctid, c.xmin, c.ctid, e.xmin, e.ctid)::text
            FROM stocker_rebuild.rc1_publication p
            LEFT JOIN {postgres.TABLE} c ON c.request_id = p.request_id
            LEFT JOIN stocker_sim.closing_equity e ON e.plan_request_id = p.request_id
            LEFT JOIN {journal.TABLE} j ON j.session = p.session
            LEFT JOIN stocker_rebuild.rc1_rehearsal r ON r.session = p.session
            LEFT JOIN LATERAL json_to_record(
                CASE WHEN p.session <= %s THEN NULL ELSE (c.frozen_input->>'snapshot')::json END)
                AS frozen(prior_request_id text, prior_digest text) ON true
            ORDER BY p.session
        """, (prefix.publications[-1][0] if skip else None,)).fetchall()
        if not publications:
            raise PlanningRefused("RC1_ORIGIN_REQUIRED", "Restore or qualify an offline origin")
        versions = tuple((row[0], row[-1]) for row in publications)
        if prefix.publications and versions[:-1] != prefix.publications:
            raise _invalid()
        first, last = publications[0][0], publications[-1][0]
        if (last > through or not calendar.is_session(first)
                or [r[0] for r in publications] != list(calendar.sessions_in_range(first, last).date)):
            raise _invalid()
        tail, checkpoints = _checkpoints(db, prefix.checkpoints)
        if tail != calendar.next_session(last).date() or db.execute(f"""
            SELECT 1 FROM {postgres.TABLE} c WHERE target_session IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM stocker_rebuild.rc1_publication p WHERE p.request_id=c.request_id)
            LIMIT 1
        """).fetchone():
            raise _invalid()
        predecessor = publications[skip - 1][3:5] if skip else (None, None)
        _history(db, publications[skip:], account, calendar, predecessor=predecessor)
        panel = rc1_collect.latest(db)
        if panel and panel[0] > last:
            raise PlanningRefused("RC1_RESTART_PANEL_PENDING", "Review the unfinished shadow publication")
        if not panel or panel[0] != last:
            raise PlanningRefused("RC1_PANEL_NOT_CURRENT", "Check the requested exchange close")
        # Restore verifies these exact panel bytes before the decision and
        # the simulator mark use their capture digest and BIL price.
        _, state = rc1_collect.restore(db, panel)
        report = rc1_report._decision(db, last, panel[3])
        rc1_integrity.verify(db, account, last, state.bill)
        if expected_publication is not None and (
                report["status"] != "observed" or report["session"] != str(last)
                or sha256(postgres.canonical_json(report)).hexdigest() != expected_publication):
            raise _invalid()
        # An already prepared opening must survive publication without a rewrite.
        rehearsals = tuple(db.execute("""
            SELECT session, ROW(xmin, ctid)::text, account FROM stocker_rebuild.rc1_rehearsal
            ORDER BY session
        """))
        if any(owner != account or day > tail or day > through for day, _, owner in rehearsals):
            raise _invalid()
        staged = tuple((day, version) for day, version, _ in rehearsals)
        if staged[:len(prefix.rehearsals)] != prefix.rehearsals:
            raise _invalid()
        verified = _Versions(versions, checkpoints, staged)
        return last, tuple(calendar.sessions_in_range(last, through).date)[1:], verified


def _review(root, day):
    path = root / "reviews" / f"{day}.json"
    if path.resolve() != path or path.exists() and not path.is_file():
        raise _invalid()
    review, settlement = rc1_rehearsal.read_review(path)
    if review.session != day or not review.reference.strip() or review.unresolved:
        raise PlanningRefused("RC1_DISTRIBUTION_DISCREPANCY", "Resolve the dated review")
    return review, settlement


def matches_ordinary_review(review, settlement, account, digest, evidence):
    """Compare a completed close to its journal without rebinding the original path."""
    if settlement != rc1_rehearsal.Settlement():
        return False
    request = v3_posting._request(str(account), digest, review.listings, (), movements=(), reviews=(),
                                  renames=(), split_changes=(), distributions=review)
    return v3_posting._matches(evidence, request)


def _scope(db, root, day, review, settlement, prepared, prices, actions, observations, *, backup=False):
    previous = closing_calendar(day).previous_session(day).date()
    key, digest = db.execute("""
        SELECT request_id, plan_digest FROM stocker_rebuild.rc1_publication WHERE session=%s
    """, (previous,)).fetchone()
    plan = v3_cycle.approved(db, day, key, digest)
    if prepared:
        # A partially executed simulator opening may already have changed BIL ownership.
        rc1_rehearsal.verify_prepared(db, day, key, digest, plan, review, settlement, prices, actions, observations,
                                      root=root, offline=not backup)
        return
    rc1_rehearsal.check_review_identity(db, plan, review)
    book = plan["shadow_book"]
    changed = {r.security_id: r.previous for r in settlement.renames}
    lots = book["holdings"] + book["entries"]
    expected = {lot["security_id"] for lot in lots}
    if db.execute("SELECT 1 FROM stocker_sim.positions WHERE security_id=%s AND shares>0", (BILL,)).fetchone():
        expected.add(BILL)
    if expected != review.listings.keys() or BILL in expected and review.listings[BILL].ticker != BILL:
        raise _invalid()
    for lot in lots:
        sid = lot["security_id"]
        item = review.listings[sid]
        if item.issuer_id != lot["issuer_id"] or changed.get(sid, item.ticker) != plan["action_tickers"][sid]:
            raise _invalid()


def _inspect(db, root, day, review, settlement, *, first, backup=False):
    """Verify local evidence without assuming any future simulated holding."""
    with db.transaction():
        db.execute("SET TRANSACTION READ ONLY")
        journal.lock_offline(db)
        prepared = db.execute("SELECT review, input_digest FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                              (day,)).fetchone()
        if (backup and prepared and rc1_daily.automatic_digest(review.reference) is None
                and not os.path.lexists(rc1_daily.receipt_path(root, day))):
            prices, actions = rc1_rehearsal.prepared_inputs(db, root, day, datetime.now(timezone.utc), prepared[1])
        else:
            prices, actions = rc1_daily.reviewed_day(db, root, day, review)
        if prepared and prepared != (rc1_rehearsal.review_pin(root, review, settlement),
                                     rc1_collect.input_digest(prices, actions)):
            raise _invalid()
        observations = rc1_rehearsal.reviewed_actions(actions, day, review, settlement)
        if first:
            _scope(db, root, day, review, settlement, prepared, prices, actions, observations, backup=backup)


def verify_published_receipts(db, root):
    """Check the same recent pins on the source and in the isolated restore."""
    pins = rc1_daily.publication_pins(db)
    for day, pin in pins.items():
        if not pin:
            raise _invalid()
        if os.path.lexists(rc1_daily.receipt_path(root, day)) or rc1_daily.pinned_receipt(db, day) is not None:
            rc1_daily.verify_day(db, root, day, expected=pin)
        else:
            # A close can precede collection. Verify the original files without issuing a receipt.
            symbols, _ = rc1_daily._inventory(db, day)
            rc1_daily._read(root, day, datetime.now(timezone.utc), symbols, pin)
    return pins


def verify_backup(db, account, session, due, *, source_root=None, expected_publication=None):
    """Verify a published prefix without advancing or clearing a staged successor."""
    calendar = closing_calendar(due)
    now = datetime.now(timezone.utc)
    if not calendar.is_session(due) or now < calendar.session_close(due).to_pydatetime() + SIP_DELAY:
        raise _invalid()
    last, pending, _ = _verified(db, account, due, calendar, expected_publication=expected_publication)
    if last != session:
        raise _invalid()
    pins = verify_published_receipts(db, source_root) if source_root is not None else {}
    if pending and source_root is not None:
        day = pending[0]
        # Only the original directory can prove the review pin. A drill compares
        # the exact journal and files and must never rebind this opening.
        if db.execute("SELECT 1 FROM stocker_rebuild.rc1_rehearsal WHERE session=%s", (day,)).fetchone():
            _inspect(db, source_root, day, *_review(source_root, day), first=True, backup=True)
    return pins


def recover(dsn: str, root: Path, account: UUID, through: date, *, apply=False, now=None, scheduled=False,
            decision_clock=None, distribution=None) -> dict:
    """Ready with pending > 0 means evidence is present. It grants no trade authority."""
    target = str(through) if type(through) is date else None
    result = dict(status="blocked", reason="RC1_RESTART_INVALID", through=target,
                  last_verified=None, session=target, pending=None, replayed=0)
    try:
        if (target is None or not dsn.strip() or not account.int or type(apply) is not bool
                or not root.is_absolute() or not root.is_dir() or root.resolve() != root):
            return result
        clock = now or datetime.now(timezone.utc)
        calendar = closing_calendar(through)
        if not calendar.is_session(through) or clock.utcoffset() is None:
            return result
        if clock < calendar.session_close(through).to_pydatetime() + SIP_DELAY:
            return result | dict(reason="ALPACA_CLOSE_NOT_READY")
        with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
            rc1_rehearsal.lock_rehearsal(db)
            last, days, prefix = _verified(db, account, through, calendar)
            result.update(last_verified=str(last), pending=len(days))
            if distribution is not None and (not apply or days != (through,) or len(prefix.publications) != 1
                                             or not prefix.rehearsals or prefix.rehearsals[-1][0] != through):
                raise _invalid()
            # Standalone manual rehearsals can use a review outside the dated collection.
            if scheduled or os.path.lexists(root / "daily") or os.path.lexists(root / "reviews"):
                with db.transaction():
                    db.execute("SET TRANSACTION READ ONLY")
                    journal.lock_offline(db)
                    for day, pin in rc1_daily.publication_pins(db).items():
                        result["session"] = str(day)
                        rc1_daily.verify_day(db, root, day, expected=pin)
            for day in days:
                result["session"] = str(day)
                if apply and distribution is None and not os.path.lexists(root / "reviews" / f"{day}.json"):
                    from . import rc1_auto_review, rc1_review_evidence

                    if os.path.lexists(rc1_review_evidence.path(root, day)):
                        rc1_auto_review.finish_saved(db, root, day, account, clock,
                                                     clock=decision_clock or (lambda: datetime.now(timezone.utc)))
                review, settlement = _review(root, day)
                if not apply:
                    _inspect(db, root, day, review, settlement, first=day == days[0])
                    continue
                options = {}
                if distribution is not None:
                    from . import rc1_late_distribution

                    _inspect(db, root, day, review, settlement, first=True)
                    options["proof"] = rc1_late_distribution.reviewed_proof(db, root, day, *distribution)
                saved = rc1_rehearsal.rehearse_locked(
                    db, dsn, day, account, root, review, clock, settlement,
                    offline=True, audit=rc1_qualify.Observation(), **options)
                if saved["status"] != "projected":
                    raise _invalid()
                last, remaining, prefix = _verified(db, account, through, calendar, prefix=prefix, final=day == through)
                if last != day:
                    raise _invalid()
                result.update(last_verified=str(day), pending=len(remaining), replayed=result["replayed"] + 1)
        if result["pending"]:
            result["evidence_only"] = True
        return result | dict(status="ready", reason=None)
    except PlanningRefused as error:
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}", error.reason):
            result["reason"] = error.reason
    except Exception:
        # Connection, file and validation exceptions can contain private data.
        pass
    return result
