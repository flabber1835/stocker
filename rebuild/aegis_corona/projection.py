"""Project only the verified Shared model. This process receives no account input."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from aegis_backup import archive, archive_commit as commit, archive_store as store, recovery
from deploy import aegis_context, testudo_host
from stocker_batch import aegis_books, aegis_journal as log
from stocker_batch.json_fields import unique_keys
from stocker_batch.planning import closing_calendar

if __package__ == "aegis_ira":
    # The fixed 5.6 offline pipe accepts one module. The reviewed helper source
    # precedes this file in that module. Neither component imports a PAPER reader.
    field = sys.modules[__name__]
else:
    from aegis_display import project as field


def _history(root, tip):
    # The cold replay already checked the epoch digest, every entry and the
    # checkpoint. Carry the original five-gap window across the epoch boundary.
    with ZipFile(root / "epoch/snapshot.zip") as source:
        sessions = source.read("books/sessions.txt").decode().splitlines()
        aegis_books.require(sessions[-1] == field.BOUNDARY)
        days, helpers, _, _ = field.boundary(source, sessions)
    for path in sorted((root / "replay/history").glob("*.json")):
        row = json.loads(log.read(path), object_pairs_hook=unique_keys)
        frame, helpers = field.advance(helpers, days[-1]["date"], row)
        days = [*days[-15:], frame]
    day = tip.reading.session
    cal = closing_calendar(day)
    expected = cal.sessions_in_range(cal.session_offset(day, -15), day)
    aegis_books.require(len(days) == 16 and [d["date"] for d in days] == [str(s.date()) for s in expected]
                        and days[-1]["affected"] == tip.reading.affected and tip.reading.voters == 60)
    return days


def _slots(tip):
    state, reading = tip.state, tip.reading
    book = state["books"][aegis_books.MAIN].book.model_dump(mode="json")
    assets = {v["sid"]: v for v in state["assets"].values()}
    aegis_books.require(book["session"] == state["session"] == str(reading.session)
                        and len(assets) == len(state["assets"]))
    slots = field.slots(book, assets, reading.target, reading.exposure)
    # Carry the provider ID only across the private projection pipe. The
    # renderer removes it before publishing the optional public label.
    identities = {}
    for key, asset in state["assets"].items():
        ticker = asset["ticker"]
        identities[ticker] = key if ticker not in identities else None
    for slot in slots:
        # A pending exit remains a holding. Do not expose intended actions.
        if slot["action"] == "OPEN":
            slot.update(symbol=None, action="-")
        elif slot["symbol"]:
            slot["action"] = "HOLD"
            key = identities.get(slot["symbol"])
            if isinstance(key, str) and len(key) == 36:
                slot["label_id"] = key
    return slots


def project(shared: Path, pins: dict) -> dict:
    """Rebuild exactly one published generation, in disposable offline scratch only."""
    aegis_books.require(pins.keys() == {"close", "lineage", "shared_sha256"})
    day = date.fromisoformat(pins["close"])
    aegis_books.require(str(day) == pins["close"] and day == testudo_host._due(aegis_context._clock()))
    digest, lineage = pins["shared_sha256"], pins["lineage"]
    archive._separate(shared)
    store.role(shared, "shared")
    frames, dates = commit.references(shared, digest, lineage)
    names = {store.ROLE, commit.path(shared, digest).name}
    names.update(f"{pin}.aegis" for pin in frames)
    names.update(f"{session}.sha256" for session in dates)
    aegis_books.require(dates and max(dates) == day and names == {p.name for p in shared.iterdir()})
    with recovery._scratch() as root:
        tip = archive._rebuild(root, shared, digest, lineage, archive._tools(None),
                               store.size(shared, digest), root)
        commit.match(shared, digest, archive._market_result(root, tip, digest))
        calendar = closing_calendar(day)
        opening = calendar.next_session(day).date()
        aegis_books.require(tip.lineage == lineage and tip.reading.session == day and tip.reading.next_open == opening)
        deadline = calendar.session_close(opening).to_pydatetime() + timedelta(minutes=45)
        result = dict(**pins, target=tip.reading.target, deadline=int(deadline.timestamp() * 1000),
                      days=_history(root, tip), slots=_slots(tip))
    aegis_books.require(day == testudo_host._due(aegis_context._clock()))
    return result
