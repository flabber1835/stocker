"""Private, pinned source for a missed, never-claimed continuation. No order transport."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import gzip
import json
from pathlib import Path

from aegis_backup import archive, archive_commit as commit, archive_store as store, envelope
from deploy import aegis_context, aegis_supplement, testudo_host
from stocker_batch import aegis_actions, aegis_books as books, aegis_journal as log, aegis_max_execution
from stocker_batch import aegis_paper, aegis_succession, figi_cache, rc1_issuer_cache, rc1_issuer_reference
from stocker_batch import rc1_actions, rc1_evidence
from stocker_batch.aegis_books import require
from stocker_batch.json_fields import unique_keys
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.planning import closing_calendar, session_input
from stocker_batch.postgres import canonical_json
from stocker_batch.v3_allocation import BILL

from . import guard, projection, sizing, vault


@dataclass(frozen=True, repr=False)
class Verified:
    shared: Path
    market: vault.Market
    seal: tuple
    close: aegis_paper.Close
    reference: bytes
    inputs: str
    scope: tuple = ()


def _seal(shared):
    """Private Linux generation. Capture identity and change times around the full frame verification."""
    archive._separate(shared)
    store.role(shared, "shared")

    def stamp(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    root = stamp(shared.lstat())
    files = tuple(sorted((p.name, stamp(envelope._regular(p, envelope._LIMIT))) for p in shared.iterdir()))
    require(root == stamp(shared.lstat()))
    return root, files


def current(verified: Verified, market: vault.Market) -> None:
    """Recheck the selected receipt and every original file without rereading the payloads."""
    try:
        require(type(verified) is Verified and verified.market == vault.Market.model_validate(market)
                and market.close == testudo_host._due(aegis_context._clock()))
        saved = commit.select(verified.shared, market.shared_sha256, market.lineage)
        require(saved["close"] == str(market.close) and _seal(verified.shared) == verified.seal)
        return
    except Exception:
        pass
    raise ValueError("Changed quiet source")


def _scope(replay, close, previous):
    """Collect only unambiguous, dated listing matches before the short account read."""
    sessions, known = [], {}
    expected, checkpoint = close.lineage, None
    # The Shared replay has already verified each context, including the native
    # response for each CUSIP. Do not infer an older listing from a current ticker.
    for path in sorted((replay / "history").iterdir(), reverse=True):
        data = log.read(path)
        row = json.loads(data, object_pairs_hook=unique_keys)
        context = log.read(replay / "context" / path.name)
        day = path.stem
        require(row["session"] == day and log.digest(data) == expected
                and log.digest(context) == row["supplement"])
        if not sessions:
            require(day == str(close.reading.session) and row["previous"] == close.parent)
            checkpoint = row["checkpoint"]
        sessions.append((day, row["decision"]["next_open"], expected))
        expected = row["previous"]
        equity = json.loads(context, object_pairs_hook=unique_keys).get("equity") or {}
        for code, blob in equity.get("listings", {}).items():
            asset = json.loads(aegis_supplement._raw(blob), object_pairs_hook=unique_keys)
            known[asset["id"], asset["symbol"], code] = day
    cache = log.read(replay / "latest.gz")
    raw = gzip.decompress(cache[64:])
    require(cache[:64] == close.lineage.encode() and log.digest(raw) == checkpoint)
    latest = json.loads(raw, object_pairs_hook=unique_keys)
    require(latest["session"] == sessions[0][0])
    active = []
    for state in (previous, latest):
        eligible = {}
        for group in ("assets", "identities"):
            for key, listing in state.get(group, {}).items():
                identity = (key, listing["ticker"], listing.get("cusip"))
                known[identity] = min(known.get(identity, state["session"]), state["session"])
                if (group == "assets" and "issuer_conflict" not in listing
                        and listing["issuer"].startswith("SEC_CIK:") and rc1_evidence.valid_cusip(identity[2])):
                    eligible[identity] = (listing["sid"], listing["issuer"], listing["figi"])
        active.append(eligible)
    bill = (str(close.marks[BILL].asset_id), BILL, aegis_context._CUSIPS[BILL])
    known[bill] = sessions[-1][0]
    # A conflicting UUID, symbol or CUSIP makes every affected identity unusable.
    counts = [Counter(column) for column in zip(*known)]
    stable = {identity for identity in active[0].keys() & active[1].keys()
              if active[0][identity] == active[1][identity]} | {bill}
    matches = tuple(sorted((*identity, day, identity in stable) for identity, day in known.items()
                           if rc1_evidence.valid_cusip(identity[2])
                           and all(c[value] == 1 for c, value in zip(counts, identity, strict=True))))
    return tuple(sessions), matches


def _previous(replay, close):
    """Recover intended ownership after the prior session's orders, including any new entries."""
    day = closing_calendar(close.reading.session).previous_session(close.reading.session).date()
    data = log.read(replay / "history" / f"{day}.json")
    require(log.digest(data) == close.parent)
    history = json.loads(data, object_pairs_hook=unique_keys)
    cache = log.read(replay / "previous.gz")
    require(cache[:64] == close.parent.encode() and history["session"] == str(day)
            and history["decision"]["target"] == close.reading.exposure)
    raw = gzip.decompress(cache[64:])
    require(log.digest(raw) == history["checkpoint"])
    state = log._decode(raw)
    book = state["books"][books.MAIN].book
    require(state["session"] == str(book.session) == str(day))
    ids = {row["sid"]: key for key, row in state["assets"].items()}
    lots = [item for item in book.holdings if not item.exit_reason] + list(book.entries)
    require(len(ids) == len(state["assets"]) and len({v.security_id for v in lots}) == len(lots))
    result = {}
    for item in lots:
        sid = item.security_id
        key = ids[sid]
        row = state["assets"][key]
        require(row["issuer"] == item.issuer_id)
        result[sid] = (key, row["ticker"], item.issuer_id, *row["figi"])
    return result, _scope(replay, close, state) if close.supplements else ()


def _material(close, market, reference, scope=()):
    reading, portfolio = close.reading, close.portfolio
    require(reading.session == market.close and close.lineage == market.lineage
            and reading.exposure == reading.target and not close.notices and not close.dividends
            and not portfolio.band and not portfolio.book.pending
            and not portfolio.book.claims and not portfolio.book.entries
            and not any(lot.exit_reason for lot in portfolio.book.holdings))
    model = projection._model(close, market.shared_sha256)
    book, _, _, _, held = sizing._read(model)
    native, ownership = {}, {}
    for lot in book.holdings:
        sid = lot.security_id
        if sid not in held:
            continue
        mark = close.marks[sid]
        asset, decision, since = close.instruments[mark.symbol]
        security = close.market.securities[sid]
        require(asset.asset_id == mark.asset_id and asset.ticker == mark.symbol == security.ticker
                and since <= market.close and security.issuer_id == lot.issuer_id
                and security.raw_close == mark.raw_close and close.market.session == market.close)
        ownership[sid] = (str(asset.asset_id), asset.ticker, lot.issuer_id, decision.composite, decision.share_class)
        native[sid] = (asset.model_dump(mode="json"), decision.model_dump(mode="json"), str(since))
    facts = dict(version=1, model=model, reading=log.decision(reading),
                 parent=close.parent, native=native, reference=log.digest(reference))
    require(bool(scope) == bool(close.supplements))
    if scope:
        facts.update(scope=scope, supplements=sorted(rc1_actions.fingerprint("cash_dividends", row)
                                                     for row in close.supplements))
    digest = log.digest(canonical_json(facts))
    return model, digest, ownership


def load(shared: Path, market: vault.Market) -> Verified:
    """The slow, fully verified replay precedes the short independent account observation."""
    try:
        market = vault.Market.model_validate(market)
        seal = _seal(shared)

        def consume(replay, close, context, digest):
            require(digest == market.shared_sha256 and context == log.read(
                replay / "context" / f"{market.close}.json"))
            saved = json.loads(context, object_pairs_hook=unique_keys).get("equity", {}).get("reference")
            reference = canonical_json(saved)
            previous, scope = _previous(replay, close)
            _, inputs, owned = _material(close, market, reference, scope)
            require(owned == (previous if close.reading.exposure else {}))
            return Verified(shared, market, seal, close, reference, inputs, scope)

        verified = projection._replay(shared, market.model_dump(mode="json"), consume)
        current(verified, market)
        return verified
    except Exception:
        pass
    raise ValueError("Unverified quiet source")


def _issuers(close, reference, ownership, now):
    bindings = {}
    if ownership:
        saved = json.loads(reference, object_pairs_hook=unique_keys)
        snapshot = rc1_issuer_reference.restore(saved["snapshot"], saved["digest"])
        observed = snapshot.observed.astimezone(rc1_issuer_cache.MARKET).date()
        for sid, identity in ownership.items():
            ticker, historical = identity[1:3]
            asset, decision, since = close.instruments[ticker]
            require(since <= observed and historical.startswith("SEC_CIK:"))
            issuer = snapshot.resolve(asset, decision, now)
            if aegis_succession._lineage(sid, historical):
                row = dict(sid=sid, ticker=ticker, issuer=historical)
                item = figi_cache.Entry(asset, close.reading.session, decision, since)
                require(aegis_succession.confirmed(row, item, issuer, close.reading.next_open))
            else:
                require(issuer == "SEC_CIK:" + historical.removeprefix("SEC_CIK:").zfill(10))
            require(issuer not in bindings.values())
            bindings[sid] = issuer
    return log.digest(canonical_json(dict(version=1, bindings=bindings, reference=log.digest(reference))))


def _disjoint(verified, previous, history):
    """The caller reads every plan from the independently pinned ledger under its writer lock."""
    require(type(history) is tuple)
    first, plans = history
    require(type(plans) is tuple and plans and plans[0].opening == first and plans[-1] == previous)
    sessions, matches = verified.scope
    dates = {day: (opening, lineage) for day, opening, lineage in sessions}
    identities = {(key, name): (code, day) for key, name, code, day, stable in matches if stable}
    listings = {(name, code) for _, name, code, _, _ in matches}
    bill = (str(verified.close.marks[BILL].asset_id), BILL)
    require(identities[bill][0] == aegis_context._CUSIPS[BILL])
    symbols, codes = {BILL}, {identities[bill][0]}
    fingerprints, held, prior = [], set(), None
    for value in plans:
        plan = guard.Plan.model_validate(value)
        require(plan.account == previous.account and (prior is None or plan.close == prior)
                and dates[str(plan.close)] == (str(plan.opening), plan.lineage)
                and {(line.asset, line.symbol) for line in plan.lines if line.start} == held)
        for line in plan.lines:  # Includes exits and any earlier entitlement, regardless of today's inventory.
            code, day = identities[str(line.asset), line.symbol]
            require(day <= str(plan.close))
            symbols.add(line.symbol)
            codes.add(code)
        held = {(line.asset, line.symbol) for line in plan.lines if line.start > line.sell or line.buy}
        prior = plan.opening
        fingerprints.append(guard.fingerprint(plan))
    seen = set()
    for row in verified.close.supplements:
        day = session_input(row["ex_date"])
        require(row["special"] is True and day <= verified.market.close and row["id"] not in seen
                and valid_paper_symbol(row["symbol"]) and (row["symbol"], row["cusip"]) in listings
                and not rc1_actions.overlaps("cash_dividends", row, symbols, codes))
        aegis_actions._payment(dict(ticker=row["symbol"], cusip=row["cusip"]), day, row)
        seen.add(row["id"])
    return log.digest(canonical_json(dict(inputs=verified.inputs, plans=fingerprints)))


def check(verified: Verified, market: vault.Market, previous: guard.Plan, now: datetime, *,
          history=None) -> tuple[dict, str, str]:
    """Revalidate the same model, predecessor and current issuer identities at both decision boundaries."""
    try:
        current(verified, market)
        previous = guard.Plan.model_validate(previous)
        close = verified.close
        reading = close.reading
        guard.opening_window(previous.close, previous.opening)
        _, cutoff = guard.opening_window(reading.session, reading.next_open)
        end = closing_calendar(reading.session).session_close(reading.next_open).to_pydatetime()
        require(guard._utc(now) and cutoff <= now < end and previous.opening == market.close
                and close.parent == previous.lineage and market.lineage != previous.lineage
                and aegis_max_execution._decision(reading, close.portfolio, previous.exposure) == previous.exposure)
        model, digest, owned = _material(close, market, verified.reference, verified.scope)
        require(digest == verified.inputs)
        if close.supplements:
            digest = _disjoint(verified, previous, history)
        expected = {(key, ticker) for key, ticker, *_ in owned.values()}
        if previous.exposure < Decimal(1):
            expected.add((str(close.marks[BILL].asset_id), BILL))
        require(expected == {(str(line.asset), line.symbol) for line in previous.lines
                             if line.start > line.sell or line.buy})
        return model, digest, _issuers(close, verified.reference, owned, now)
    except Exception:
        pass
    raise ValueError("Unproven quiet continuation")
