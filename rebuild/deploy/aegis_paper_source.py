"""Read-only Aegis Max close replay, held under the daily writer's lock."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from decimal import Decimal
from functools import partial
import gzip
from importlib import util
import os
from pathlib import Path
from threading import local
from uuid import UUID

from deploy import aegis_context, aegis_max, aegis_ownership, release_digest, testudo_host
from stocker_batch import aegis_books as books, aegis_journal as ledger
from stocker_batch import aegis_delivery, aegis_paper, testudo_source, wealth_v3
from stocker_batch import aegis_issuer, aegis_payments
from stocker_batch.aegis_books import require
from stocker_batch.planning import closing_calendar
from stocker_batch.v3_allocation import BILL


# The reviewed daily installation, independent of the PAPER release and mutable status.
_REVISION = "f104a8998cbd5aa614f3bb8e4f2cfdc52ef5ec33"
_ROOT = Path("/home/stocker-testudo/testudo/research") / ("max-" + _REVISION)
_APP = "d229c18edf73eaf80f0af60fa6943dd50a22ce1e57f498ad0af944aa1c04faf8"
_ANCHOR = "8855cd6c4e1ec4bf41f98b7d78d670a0480e01eaf38f7d2b2a556ba8b4427829"
_active = local()


def _collector():
    require(_ROOT.resolve(strict=True) == _ROOT and release_digest.application(_ROOT) == _APP)
    from deploy import aegis_daily as reference

    path = _ROOT / "rebuild/deploy/aegis_daily.py"
    require(ledger.read(path) == Path(reference.__file__).read_bytes())
    spec = util.spec_from_file_location("_verified_aegis_daily", path)
    daily = util.module_from_spec(spec)
    spec.loader.exec_module(daily)
    return daily


def _assemble(tip, record, bill, parent):
    state, reading = tip.state, tip.reading
    portfolio = state["books"][books.MAIN]
    day = reading.session
    require(record.receipt.session == record.catalog.session == portfolio.book.session == day
            and record.receipt.version == "rc1-daily-1" and not record.catalog.missing)
    listing = record.catalog.entries.get(bill)
    require(listing and listing.asset.asset_id == bill and listing.asset.ticker == BILL
            and listing.decision.status == "excluded" and listing.decision.composite
            and listing.decision.share_class and listing.decision.broad)
    marks = {BILL: testudo_source._mark(record, BILL, bill)}
    require(marks[BILL].raw_close == Decimal(str(state["context"]["bil_close"])))
    ids = {x["sid"]: UUID(key) for key, x in state["assets"].items()}
    require(len(ids) == len(state["assets"]))
    securities, instruments, assets = {}, {}, {}
    eligible = record.eligible
    for lot in books.lots(portfolio.book):
        sid = lot.security_id
        require(sid in ids and sid != BILL)
        if sid in marks:
            require(securities[sid].issuer_id == lot.issuer_id and marks[sid].asset_id == ids[sid])
            continue
        key = ids[sid]
        asset = state["assets"][str(key)]
        symbol = asset["ticker"]
        item = eligible.get(key)
        require(item and item.asset.asset_id == key and item.asset.ticker == symbol
                and symbol != BILL and symbol not in instruments and item.since and item.since <= day
                and item.decision.composite and item.decision.share_class
                and asset["figi"] == [item.decision.composite, item.decision.share_class])
        mark = testudo_source._mark(record, symbol, key)
        row = books.row(asset)
        require(row.issuer_id == lot.issuer_id and row.raw_close == mark.raw_close)
        marks[sid], securities[sid], assets[sid] = mark, row, asset
        instruments[symbol] = item.asset, item.decision, item.since
    nav = books.value(portfolio.book, assets)
    require(nav > 0 and len({m.asset_id for m in marks.values()}) == len(marks))
    market = wealth_v3.Market(session=day, securities=securities)
    assets[BILL] = {"cusip": aegis_context._CUSIPS[BILL]}
    notices = aegis_delivery.notices(record.actions, reading.next_open, marks, assets, state.get("announcements"))
    dividends = aegis_payments.dividends(record.actions, reading.next_open, marks, assets)
    supplements = tuple(r for r in record.actions.groups.get("cash_dividends", ())
                        if r.get("special") and r.get("ex_date") and r["ex_date"] <= str(day))
    blocked = aegis_issuer.quarantined(state["assets"], state.get("identities"))
    quarantined = tuple(sorted(row.ticker for row in securities.values() if row.issuer_id in blocked))
    return aegis_paper.Close(reading, portfolio, market, marks, instruments, nav,
                             tip.lineage, parent, record.receipt_sha256, notices, dividends, supplements, quarantined)


def _replay(daily, db, opening, bill, installed, *, continuation=False):
    """Replay the full controller path and independently rebuild the latest native transition."""
    seed, prior, pin = installed
    require(pin == _ANCHOR and db.read_only is True and db.autocommit
            and db.execute("SHOW transaction_read_only").fetchone() == ("on",))
    controller, reading = aegis_max.checked(daily.SNAPSHOT)
    state = ledger.unpack(seed)
    books.validate(state, controller)
    root = daily.WORK
    paths = sorted((root / "history").glob("*.json"))
    receipts = daily.testudo_ingest.sessions(db)
    require(paths and reading.session == daily.FIRST
            and receipts and max(receipts) < opening
            and [p.name for p in paths] == sorted(p.name for p in (root / "context").glob("*.json")))
    total = len(paths)
    if continuation and total >= 2 and os.path.lexists(root / "previous.gz"):
        observations = dict(db.execute("SELECT session, digest FROM testudo_evidence.days"))
        tip = ledger.restore(root, seed, pin, controller, reading, receipts, observations,
                             repair=False, predecessor=True)
        state, reading, pin = tip.state, tip.reading, tip.lineage
        prior = daily._observation(db, reading.session, receipts[reading.session]).actions
        paths = paths[-1:]
    for path in paths:
        day = reading.next_open
        require(day < opening and path.name == f"{day}.json")
        raw = ledger.read(path)
        require(day in receipts)
        record = daily._observation(db, day, receipts[day])
        payload = ledger.read(root / "context" / path.name)
        rebuilt, expected, checkpoint = ledger.transition(
            ledger.Verified(state, reading, pin), controller, record, prior, payload, aegis_context.decode,
            unheld=partial(aegis_ownership.proof, daily.SNAPSHOT, root, state, lineage=pin))
        require(raw == expected)
        state, reading = rebuilt.state, rebuilt.reading
        parent, pin, prior = pin, ledger.digest(raw), record.actions
    require(reading.next_open == opening and reading.voters == 60
            and reading.session == closing_calendar(opening).previous_session(opening).date())
    status = dict(profile=ledger.VERSION, session=str(reading.session), next_open=str(opening),
                  lineage=pin, voters=reading.voters, trading_enabled=False,
                  target=reading.target, days=total)
    cache = ledger.read(root / "latest.gz")
    require(ledger.read(root / "status.json") == ledger.encode(status)
            and cache[:64] == pin.encode() and gzip.decompress(cache[64:]) == checkpoint)
    return _assemble(ledger.Verified(state, reading, pin), record, bill, parent)


def _stamp(daily):
    """Detect in-place writes or replacements, including replacement of the lock itself."""
    root = daily.WORK
    require(not os.path.lexists(root / "ATTENTION")
            and testudo_host._disabled(daily.BASE / "state")["certified_for_trading"] is False)
    paths = [root, root / ".writer.lock", root / "identity.json", root / "status.json",
             root / "latest.gz", daily.SNAPSHOT, _ROOT / "seed.json.gz", _ROOT / "initial-actions.json"]
    if os.path.lexists(daily.RECOVERY):
        paths.append(daily.RECOVERY)
    if os.path.lexists(root / "previous.gz"):
        paths.append(root / "previous.gz")
    for base in (root, daily.RECOVERY):
        for folder in ("history", "context"):
            if base == root or os.path.lexists(base / folder):
                paths.append(base / folder)
                paths.extend(sorted((base / folder).glob("*.json")))
    return [(p, s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns)
            for p in paths for s in (p.lstat(),)]


def current(close, *, recovery=False):
    """Recheck at dispatch, including while the isolated PAPER environment is active."""
    active = getattr(_active, "source", None)
    require(active is not None)
    held, expected, daily, stamp, lookup_only = active
    require(recovery is lookup_only and close is held and close == expected and _stamp(daily) == stamp)


def require_complete(close):
    """New no-trade evidence needs both archives, even in a recovery invocation."""
    current(close, recovery=True)
    daily = _active.source[2]
    # locked() already compared every available copy. Its unchanged stamp
    # binds those exact bytes. Here we also require complete coverage.
    for folder in ("context", "history"):
        primary = {p.name for p in (daily.WORK / folder).glob("*.json")}
        require(primary and {p.name for p in daily._retained(folder).glob("*.json")} == primary)
    current(close, recovery=True)


@contextmanager
def locked(opening: date, bill: UUID, *, recovery=False, continuation=False):
    require(type(recovery) is bool and type(opening) is date and type(bill) is UUID and bill.int
            and closing_calendar(opening).is_session(opening) and not hasattr(_active, "source"))
    daily = _collector()
    daily._guard()
    require(opening > daily.FIRST and (daily.WORK / ".writer.lock").is_file())
    with daily._exclusive():
        stamp = _stamp(daily)
        daily._inventory(allow_missing=recovery)
        installed = daily._installed()
        with daily._reader() as db:
            db.read_only = True
            close = _replay(daily, db, opening, bill, installed, continuation=continuation)
        daily._guard()
        _active.source = close, deepcopy(close), daily, stamp, recovery
        try:
            current(close, recovery=recovery)
            yield close
        finally:
            del _active.source
