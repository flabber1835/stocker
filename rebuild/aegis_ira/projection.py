"""Offline held Shared replay. No account inputs, private archive or order plans."""

from datetime import date, timedelta
import gzip
import json
from pathlib import Path

from aegis_backup import archive, archive_commit as commit, archive_days, archive_store as store, recovery
from deploy import aegis_context, aegis_paper_source as source, testudo_host
from stocker_batch import aegis_journal as log, aegis_max_execution, testudo_evidence
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.planning import closing_calendar, decimal_text
from stocker_batch.postgres import canonical_json
from stocker_batch.v3_allocation import BILL


def _model(close, digest):
    reading, portfolio, marks = close.reading, close.portfolio, close.marks
    target = aegis_max_execution._decision(reading, portfolio, None)
    book = portfolio.book
    deadline = closing_calendar(reading.session).session_close(reading.next_open).to_pydatetime()
    require(reading.voters == 60 and all(valid_paper_symbol(m.symbol) for m in marks.values()))
    intended = {lot.security_id for lot in book.holdings if not lot.exit_reason}
    intended.update(entry.security_id for entry in book.entries)
    if not target:
        intended.clear()
    assets = [dict(id=str(marks[sid].asset_id), symbol=marks[sid].symbol)
              for sid in [*sorted(intended), BILL]]
    blocked = bool(close.notices or any(marks[sid].symbol in close.quarantined for sid in intended))
    model = dict(close=str(reading.session), next=str(reading.next_open),
                 deadline=int((deadline + timedelta(minutes=45)).timestamp() * 1000),
                 lineage=close.lineage, shared_sha256=digest, receipt=close.receipt,
                 target=decimal_text(target), nav=str(close.nav), blocked=blocked, assets=assets,
                 portfolio=portfolio.model_dump(mode="json"),
                 marks={sid: m.model_dump(mode="json") for sid, m in marks.items()})
    require(len(canonical_json(model)) <= 512 << 10)
    return model


def _assemble(replay, tip, record):
    day = tip.reading.session
    raw = log.read(replay / "history" / f"{day}.json")
    require(log.digest(raw) == tip.lineage)
    history = json.loads(raw, object_pairs_hook=unique_keys)
    require(history["receipt"] == record.receipt_sha256 and history["observation"] == record.digest
            and history["decision"] == log.decision(tip.reading))
    # Use the same native catalog, FIGI, raw mark and shadow NAV checks as the
    # installed opening source. The BIL identity comes only from this close.
    bill, = (key for key, item in record.catalog.entries.items() if item.asset.ticker == BILL)
    return source._assemble(tip, record, bill, store.pin(history["previous"]))


def project(shared: Path, pins: dict) -> dict:
    """Rebuild the selected generation once, retaining its verified tip only in memory."""
    return _replay(shared, pins, lambda _, close, context, digest: _model(close, digest))


def _replay(shared, pins, consume):
    """Consume the native tip and its verified context before the scratch tree closes."""
    require(pins.keys() == {"close", "lineage", "shared_sha256"})
    day = date.fromisoformat(pins["close"])
    require(str(day) == pins["close"] and day == testudo_host._due(aegis_context._clock()))
    digest, lineage = pins["shared_sha256"], pins["lineage"]
    archive._separate(shared)
    store.role(shared, "shared")
    frames, days = commit.references(shared, digest, lineage)
    names = {store.ROLE, commit.path(shared, digest).name}
    names.update(f"{pin}.aegis" for pin in frames)
    names.update(f"{session}.sha256" for session in days)
    require(days and max(days) == day and names == {p.name for p in shared.iterdir()})
    # The market-only path of archive.restore, with the verified tip still
    # available inside its scratch context. No retained tree or writer lock.
    with recovery._scratch() as root:
        tip = archive._rebuild(root, shared, digest, lineage, archive._tools(None),
                               store.size(shared, digest), root)
        commit.match(shared, digest, archive._market_result(root, tip, digest))
        require(tip.lineage == lineage and tip.reading.session == day)
        folder = root / "day"
        store.open_into(shared, days[day], folder)
        row, context = archive_days._read(folder, day)
        record = testudo_evidence._decode(*row[:3], gzip.decompress(row[3]))
        replay = root / "replay"
        result = consume(replay, _assemble(replay, tip, record), context, digest)
    require(day == testudo_host._due(aegis_context._clock()))
    return result
