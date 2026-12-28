"""Read-only Aegis Max close replay, held under the daily writer's lock."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from decimal import Decimal
import gzip
from importlib import util
import os
from pathlib import Path
from threading import local
from uuid import UUID

from deploy import aegis_context, aegis_max, release_digest, testudo_host
from stocker_batch import aegis_books as books, aegis_journal as ledger, aegis_market, aegis_panel
from stocker_batch import aegis_paper, testudo_source, wealth_v3
from stocker_batch.aegis_books import require
from stocker_batch.planning import closing_calendar
from stocker_batch.v3_allocation import BILL


# The reviewed daily installation, independent of the PAPER release and mutable status.
_REVISION = "9e72e949ab219a64008f9da9a485a31a688f08ff"
_ROOT = Path("/home/stocker-testudo/testudo/research") / ("max-" + _REVISION)
_APP = "152e6c2feb888db7aa5e24e0a2fd4b59e81edd98e613f8889db3dc06160ca44c"
_ANCHOR = "d056f3c98ad2f1746c3de33881b1e05e0b21ec984d8b535da46a613655f92994"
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
        require(sid in ids and sid not in marks)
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
    return aegis_paper.Close(reading, portfolio, market, marks, instruments, nav,
                             tip.lineage, parent, record.receipt_sha256)


def _replay(daily, db, opening, bill, installed):
    """Rebuild every post-v7 book and ballot. The collector's restore can repair a cache."""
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
    for path in paths:
        day = reading.next_open
        require(day < opening and path.name == f"{day}.json")
        raw = ledger.read(path)
        require(day in receipts)
        record = daily._observation(db, day, receipts[day])
        payload = ledger.read(root / "context" / path.name)
        quotes, yields = aegis_context.decode(payload, day, record)
        previous = aegis_market.State.model_validate_json(ledger.encode(state["context"]))
        context = aegis_market.advance(previous, quotes, yields)
        cross = aegis_panel.roll(state, record, prior)
        state, close = books.advance(state, controller, cross, context)
        reading = controller.advance(close)
        books.validate(state, controller)
        checkpoint = ledger.serialize(state)
        expected = dict(version=ledger.VERSION, session=str(day), previous=pin,
                        receipt=record.receipt_sha256, observation=record.digest,
                        supplement=ledger.digest(payload), checkpoint=ledger.digest(checkpoint),
                        positions=ledger._positions(state), ballot=ledger._ballot(controller, reading),
                        rate_asof=str(context.rate_asof), rise_bp=context.rise_bp,
                        close=close.model_dump(mode="json"), decision=ledger.decision(reading))
        require(raw == ledger.encode(expected))
        parent, pin, prior = pin, ledger.digest(raw), record.actions
    require(reading.next_open == opening and reading.voters == 60
            and reading.session == closing_calendar(opening).previous_session(opening).date())
    status = dict(profile=ledger.VERSION, session=str(reading.session), next_open=str(opening),
                  lineage=pin, voters=reading.voters, trading_enabled=False,
                  target=reading.target, days=len(paths))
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
    for folder in ("history", "context"):
        paths.append(root / folder)
        paths.extend(sorted((root / folder).glob("*.json")))
    return [(p, s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns)
            for p in paths for s in (p.lstat(),)]


def current(close):
    """Recheck at dispatch, including while the isolated PAPER environment is active."""
    active = getattr(_active, "source", None)
    require(active is not None)
    held, expected, daily, stamp = active
    require(close is held and close == expected and _stamp(daily) == stamp)


@contextmanager
def locked(opening: date, bill: UUID):
    require(type(opening) is date and type(bill) is UUID and bill.int
            and closing_calendar(opening).is_session(opening) and not hasattr(_active, "source"))
    daily = _collector()
    daily._guard()
    require(opening > daily.FIRST and (daily.WORK / ".writer.lock").is_file())
    with testudo_host._locked(daily.WORK):
        stamp = _stamp(daily)
        installed = daily._installed()
        with daily._reader() as db:
            db.read_only = True
            close = _replay(daily, db, opening, bill, installed)
        daily._guard()
        _active.source = close, deepcopy(close), daily, stamp
        try:
            current(close)
            yield close
        finally:
            del _active.source
