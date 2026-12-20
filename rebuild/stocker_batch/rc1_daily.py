"""Capture one dated RC1 market observation independently of close publication."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import date, datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
from typing import Annotated, Literal

import psycopg
from pydantic import AwareDatetime, Field

from . import figi, postgres, rc1_actions, rc1_collect, rc1_prices, sentinel_checkpoints
from .alpaca_data import MARKET_ZONE, SIP_DELAY, MarketData
from .paper_price_refresh import publish_bytes
from .planning import Contract, PlanningRefused, Session, closing_calendar
from .v3_allocation import BILL


Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PUBLISHED_WINDOW = 7


class Receipt(Contract):
    version: Literal["rc1-daily-1", "rc1-daily-recovered-1"]
    session: Session
    captured_at: AwareDatetime
    catalog_sha256: Digest
    input_sha256: Digest

    def encode(self):
        return postgres.canonical_json(self.model_dump(mode="json"))


def _invalid():
    return PlanningRefused("RC1_DAILY_INVALID", "Check the original daily capture and dated catalog")


def receipt_path(root: Path, day: date) -> Path:
    path = root / "daily" / f"{day}.json"
    if root.resolve() != root or path.parent.is_symlink() or path.is_symlink():
        raise _invalid()
    return path


def completed_session(clock: datetime):
    """Return the calendar and latest exchange session eligible for recovery."""
    if clock.utcoffset() is None:
        raise PlanningRefused("RC1_CLOCK_INVALID", "Require an aware clock")
    local = clock.astimezone(MARKET_ZONE)
    calendar = closing_calendar(local.date())
    day = calendar.date_to_session(local.date(), direction="previous").date()
    if local < calendar.session_close(day).to_pydatetime() + SIP_DELAY:
        day = calendar.previous_session(day).date()
    return calendar, day


def _ready(day, stamp, *, later=False):
    cal = closing_calendar(day)
    if (stamp.utcoffset() is None or not cal.is_session(day)
            or stamp < cal.session_close(day).to_pydatetime() + SIP_DELAY):
        raise _invalid()
    observed = stamp.astimezone(MARKET_ZONE).date()
    if (observed <= day if later else observed != day):
        raise _invalid()


def _basis(prices):
    # A later split can rescale a historical quote. Do not silently use the new basis.
    for quote in prices.equities.values():
        bar = quote.bars[-1]
        if bar and (quote.raw_open != quote.signal_open or float(bar.raw_close) != bar.signal_close):
            raise PlanningRefused("RC1_PRICE_BASIS_CONFLICT", "Review retrospective split adjustments")


def _inventory(db, day):
    catalog, eligible = rc1_collect.inventory(db, day)
    if not eligible or catalog.session != day:
        raise _invalid()
    rows = []
    for key, entry in sorted(catalog.entries.items()):
        if (key != entry.asset.asset_id or entry.observed > day or not entry.since or entry.since > day):
            raise _invalid()
        rows.append(dict(asset=entry.asset.model_dump(mode="json"), observed=str(entry.observed),
                         since=str(entry.since), decision=entry.decision.model_dump(mode="json")))
    if len({v.asset.ticker for v in catalog.entries.values()}) != len(rows):
        raise _invalid()
    digest = sha256(postgres.canonical_json(dict(session=str(day), policy=figi.POLICY, rows=rows)))
    return {v.asset.ticker for v in eligible.values()}, digest.hexdigest()


def _read(root, day, now, symbols, digest):
    prices, actions = rc1_collect.recover_inputs(root, day, now, symbols, digest)
    if (prices.equities.keys() != symbols | {BILL} or not prices.equities[BILL].bars[-1]
            or set(prices.spy) != {day, closing_calendar(day).previous_session(day).date()}):
        raise _invalid()
    return prices, actions


def formation_seed(db, day) -> str | None:
    """A retrospective origin owns a formation panel instead of a dated observation."""
    row = db.execute(f"""
        SELECT c.result->'plan'->'formation'->>'sha256'
        FROM stocker_rebuild.rc1_publication p
        JOIN stocker_rebuild.rc1_panel m ON (m.session,m.digest)=(p.session,p.capture)
        JOIN {postgres.TABLE} c ON c.request_id=p.request_id
        WHERE p.session=%s AND p.seed IS NOT NULL AND m.initial
          AND c.result->>'plan_digest'=p.plan_digest
          AND c.result->'plan'->'formation'->>'capture'=encode(p.capture,'hex')
          AND m.evidence=%s || (c.result->'plan'->'formation'->>'sha256')
          AND NOT EXISTS (SELECT FROM stocker_rebuild.rc1_publication WHERE session<>p.session)
    """, (day, rc1_collect.FORMATION)).fetchone()
    return row[0] if row and re.fullmatch("[0-9a-f]{64}", row[0]) else None


def publication_pins(db) -> dict[date, bytes]:
    """Oldest first. A missing link must never send a published day to the provider."""
    rows = db.execute("""
        SELECT p.session, r.input_digest
        FROM stocker_rebuild.rc1_publication p
        LEFT JOIN stocker_rebuild.rc1_rehearsal r
          ON (r.session, r.account) = (p.session, p.account)
         AND (r.request_id, r.plan_digest) = (
             SELECT prev.request_id, prev.plan_digest FROM stocker_rebuild.rc1_publication prev
             WHERE prev.session < p.session AND prev.account = p.account
             ORDER BY prev.session DESC LIMIT 1)
        WHERE p.seed IS NULL ORDER BY p.session DESC LIMIT %s
    """, (PUBLISHED_WINDOW,)).fetchall()
    # None means unpublished to the capture path. Empty bytes are an invalid pin.
    return {day: digest or b"" for day, digest in reversed(rows)}


def review_reference(review, seconds, receipt_digest, fingerprint):
    prefix = f"auto:{seconds:010d}:"
    content = postgres.canonical_json(review.model_dump(mode="json", exclude={"reference"}))
    body = receipt_digest + fingerprint
    checksum = sha256(prefix.encode() + body + content).digest()[:8]
    return prefix + urlsafe_b64encode(body + checksum).decode("ascii")


def check_automatic(review, settlement):
    ref = review.reference
    seal = automatic_digest(ref)
    if review.deferred and (seal is None or review.releases):
        raise _invalid()
    if seal is not None:
        _, seconds, payload = ref.split(":")
        fingerprint = urlsafe_b64decode(payload)[32:40]
        if (settlement.model_dump(exclude_defaults=True)
                or ref != review_reference(review, int(seconds), seal, fingerprint)):
            raise _invalid()


def automatic_digest(reference):
    if not reference or not re.match(r"auto:[0-9]", reference):
        return None
    if not re.fullmatch(r"auto:[0-9]{10}:[A-Za-z0-9_-]{64}", reference):
        raise _invalid()
    return urlsafe_b64decode(reference.rsplit(":", 1)[1])[:32]


def pinned_receipt(db, day, *, root=None):
    row = db.execute("""
        SELECT a.evidence->'distributions'->>'reference',
               a.evidence->'distributions'->'deferred'->>'evidence_sha256', r.account
        FROM stocker_rebuild.rc1_rehearsal r JOIN stocker_sim.opening_actions a
          ON (a.plan_request_id, a.session) = (r.request_id, r.session)
        WHERE r.session=%s
    """, (day,)).fetchone()
    if row and row[1] is not None and root is not None:
        from . import rc1_review_evidence

        observed, digest = rc1_review_evidence.read(root, day)
        if digest != row[1] or observed.account != row[2]:
            raise _invalid()
    return automatic_digest(row[0]) if row else None


def verify_day(db, root: Path, day: date, *, expected=None, now=None) -> tuple[rc1_prices.Prices, rc1_actions.Capture]:
    """Read the original files and full dated catalog. Never repair missing evidence."""
    return verified_receipt(db, root, day, expected=expected, now=now)[0]


def reviewed_day(db, root, day, review):
    review.require_automatic()
    seal = automatic_digest(review.reference)
    if seal is None:
        return verify_day(db, root, day)
    cutoff = None
    if review.pending or review.releases or review.deferred:
        stamp = datetime.fromtimestamp(int(review.reference.split(":")[1]), timezone.utc)
        _ready(day, stamp)
        # The automatic reference retains whole seconds only.
        cutoff = stamp.replace(microsecond=999999)
    if review.deferred:
        from . import rc1_review_evidence

        saved, proof = rc1_review_evidence.read(root, day)
        previous = closing_calendar(day).previous_session(day).date()
        owner = db.execute("SELECT account FROM stocker_rebuild.rc1_publication WHERE session=%s",
                           (previous,)).fetchone()
        if (owner != (saved.account,) or proof != review.deferred.evidence_sha256 or saved.receipt != seal.hex()
                or saved.listings != review.listings or saved.observed.replace(microsecond=0) != stamp
                or saved.observed > review.deferred.decided_at):
            raise _invalid()
        # A published review can precede opening preparation. A manual predecessor
        # pins market inputs in the journal, but not the original receipt bytes.
        if not db.execute("SELECT 1 FROM stocker_rebuild.rc1_rehearsal WHERE session=%s", (day,)).fetchone():
            _, prior = verified_receipt(db, root, previous, expected=publication_pins(db).get(previous),
                                        now=saved.observed)
            if prior.hex() != saved.previous_receipt:
                raise _invalid()
        cutoff = saved.observed
    frozen, digest = verified_receipt(db, root, day, now=cutoff)
    if digest != seal:
        raise _invalid()
    if review.pending:
        _pending_prices(db, root, day, review, frozen, cutoff)
    return frozen


def _pending_prices(db, root, day, review, frozen, cutoff):
    from . import rc1_pending_prices, v3_posting

    if review.session != day:
        raise _invalid()
    # Completed reviews can outlive the preceding session's retained receipt.
    completed = db.execute("""
        SELECT r.review, a.evidence->'pending_review'->>'directory', r.input_digest
        FROM stocker_rebuild.rc1_publication p
        JOIN stocker_rebuild.rc1_rehearsal r USING (session, account)
        JOIN stocker_sim.opening_actions a ON (a.session, a.plan_request_id) = (r.session, r.request_id)
        WHERE p.session=%s
    """, (day,)).fetchone()
    if completed:
        pin, directory, inputs = completed
        if pin != v3_posting.pending_pin(directory, review) or inputs != rc1_collect.input_digest(*frozen):
            raise _invalid()
        return
    previous = closing_calendar(day).previous_session(day).date()
    before = verify_day(db, root, previous, expected=publication_pins(db).get(previous), now=cutoff)
    catalogs = (rc1_collect.inventory(db, d)[0] for d in (previous, day))
    rc1_pending_prices.verify(review, before, frozen, *catalogs)


def _receipt_bytes(root, day):
    path = receipt_path(root, day)
    if not path.is_file() or path.stat().st_size > 1024:
        raise _invalid()
    return path.read_bytes()


def verified_receipt(db, root, day, *, expected=None, now=None):
    """Hash exactly the receipt bytes used to verify the input and catalog."""
    try:
        data = _receipt_bytes(root, day)
        return _verify_receipt(db, root, day, data, expected, now=now), sha256(data).digest()
    except (ValueError, OSError, EOFError):
        raise _invalid() from None


def _header(db, root, day, data, expected, now):
    receipt = Receipt.model_validate_json(data)
    seal = pinned_receipt(db, day, root=root) if expected is not None else None
    if (data != receipt.encode() or receipt.session != day
            or expected is not None and receipt.input_sha256 != expected.hex()
            or seal is not None and sha256(data).digest() != seal
            or now is not None and receipt.captured_at > now):
        raise _invalid()
    later = receipt.version == "rc1-daily-recovered-1"
    _ready(day, receipt.captured_at, later=later)
    if later and receipt.captured_at > datetime.now(timezone.utc):
        raise _invalid()
    return receipt


def timer_check(db, root, day, pin, clock):
    """An idle timer can skip a provider wake. It cannot authorize replay."""
    local = clock.astimezone(MARKET_ZONE)
    if local.weekday() < 5 and 18 <= local.hour <= 22 and 40 <= local.minute < 45:
        try:
            _header(db, root, day, _receipt_bytes(root, day), pin, clock)
        except (ValueError, OSError, EOFError):
            raise _invalid() from None
    else:
        verify_day(db, root, day, expected=pin)


def _verify_receipt(db, root, day, data, expected, *, now=None):
    receipt = _header(db, root, day, data, expected, now)
    symbols, fingerprint = _inventory(db, day)
    if receipt.catalog_sha256 != fingerprint:
        raise _invalid()
    result = _read(root, day, receipt.captured_at, symbols, bytes.fromhex(receipt.input_sha256))
    if receipt.version == "rc1-daily-recovered-1":
        _basis(result[0])
    return result


def require_repairable(root, day, data=None):
    """A missing receipt can already have consumers outside the opening journal."""
    from . import rc1_rehearsal, rc1_review_evidence as observations

    candidate = sha256(data).digest() if data is not None else None
    path = root / "reviews" / f"{day}.json"
    if os.path.lexists(path):
        if path.resolve() != path or not path.is_file():
            raise _invalid()
        review, _ = rc1_rehearsal.read_review(path)
        expected = automatic_digest(review.reference)
        if review.session != day or expected is not None and expected != candidate:
            raise _invalid()
    if not os.path.lexists(root / observations.FOLDER):
        return
    following = closing_calendar(day).next_session(day).date()
    for session in (day, following):
        if os.path.lexists(observations.path(root, session)):
            record, _ = observations.read(root, session)
            required = record.receipt if session == day else record.previous_receipt
            if candidate is None or candidate.hex() != required:
                raise _invalid()


def restore_receipt(db, root, day, data, pin, now):
    """Validate a retained receipt against the running installation before linking it."""
    path = receipt_path(root, day)
    # A retained observation may precede the opening. Only then is there no pin.
    if pin == b"" or len(data) > 1024:
        raise _invalid()
    require_repairable(root, day, data)
    _verify_receipt(db, root, day, data, pin, now=now)
    try:
        _publish(root, path, data)
    except FileExistsError:
        if receipt_path(root, day).read_bytes() != data:
            raise _invalid() from None


def _batches(root, day, symbols, now, source):
    prices = rc1_prices.capture(root, source, day, symbols, now, initial=False)
    actions = rc1_actions.capture(root, source, day, day)
    return rc1_collect.input_digest(prices, actions)


def capture_day(db, root: Path, day: date, now: datetime, *, clock, expected=None):
    return _capture(db, root, day, now, clock=clock, later=False, expected=expected)


def recover_day(db, root: Path, day: date, now: datetime, *, clock, expected=None):
    """Materialize a missing retrospective receipt without changing its inventory."""
    return _capture(db, root, day, now, clock=clock, later=True, expected=expected)


def _existing(db, root, day, now, expected, account):
    if account is not None:
        # Scheduled capture may race with an opening after the inventory check.
        from . import rc1_schedule

        _, pins = rc1_schedule.collection_pins(db, account, day, closing_calendar(day), allow_empty=True)
        expected = rc1_schedule.receipt_pin(pins, day)
    try:
        data = _receipt_bytes(root, day)
        require_repairable(root, day, data)
        return _verify_receipt(db, root, day, data, expected, now=now)
    except (ValueError, OSError, EOFError):
        raise _invalid() from None


def _capture(db, root, day, now, *, clock, later, expected, account=None):
    _ready(day, now, later=later)
    path = receipt_path(root, day)
    if path.exists():
        return _existing(db, root, day, clock(), expected, account)
    require_repairable(root, day)
    symbols, fingerprint = _inventory(db, day)
    prepared = db.execute("SELECT input_digest FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                          (day,)).fetchone()
    if expected is not None and prepared != (expected,):
        raise _invalid()
    if prepared:
        if not prepared[0] or pinned_receipt(db, day) is not None:
            raise _invalid()
        digest = prepared[0]
    else:
        try:
            # Publication may have been interrupted after the last durable batch.
            digest = _batches(root, day, symbols, now, None)
        except PlanningRefused as error:
            if error.reason not in {"RC1_PRICE_CAPTURE_MISSING", "RC1_ACTION_CAPTURE_MISSING"}:
                raise
            if path.exists():
                return _existing(db, root, day, clock(), expected, account)
            digest = _batches(root, day, symbols, now, MarketData())
    result = _read(root, day, now, symbols, digest)
    if later:
        _basis(result[0])
    stamp = clock()
    _ready(day, stamp, later=later)
    if stamp < now or stamp.astimezone(MARKET_ZONE).date() != now.astimezone(MARKET_ZONE).date():
        raise _invalid()
    version = "rc1-daily-recovered-1" if later else "rc1-daily-1"
    receipt = Receipt(version=version, session=str(day), captured_at=stamp.astimezone(timezone.utc),
                      catalog_sha256=fingerprint, input_sha256=digest.hex())
    require_repairable(root, day, receipt.encode())
    try:
        _publish(root, path, receipt.encode())
    except FileExistsError:
        return _existing(db, root, day, clock(), expected, account)
    return result


def _publish(root, path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    publish_bytes(path, data)


def run(dsn, root, day, now, *, account, clock, verify_only=False):
    try:
        with psycopg.connect(dsn, autocommit=True) as db:
            with db.transaction():
                sentinel_checkpoints.lock_offline(db)
            if verify_only:
                _ready(day, now)
                _existing(db, root, day, now, None, account)
            else:
                _capture(db, root, day, now, clock=clock, later=False, expected=None, account=account)
        return dict(session=str(day), status="captured")
    except PlanningRefused as error:
        return dict(session=str(day), status="blocked", reason=error.reason)
