"""Append-only Aegis Max history. The compressed latest-state cache is replaceable."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile
from uuid import UUID

from . import aegis_amendments, aegis_books as books, aegis_cash, aegis_market, aegis_max, aegis_panel
from . import aegis_reviewed, testudo, testudo_scaling
from .aegis_books import require
from .json_fields import unique_keys
from .planning import PlanningRefused
from .v3_allocation import BILL

VERSION = "aegis-max-daily/1"


def digest(raw):
    return sha256(raw).hexdigest()


def encode(value):
    # Preserve the order of the previous leader basket for float summation.
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def read(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and not info.st_mode & 0o077)
    return path.read_bytes()


def write(path, data, *, cache=False):
    """One locked writer. Publish only complete files and leave committed dates intact."""
    if not cache and os.path.lexists(path):
        require(read(path) == data)
        return
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if not cache and os.path.lexists(path):
            require(read(path) == data)
        else:
            os.replace(name, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        Path(name).unlink(missing_ok=True)


def unpack(data):
    return _decode(gzip.decompress(data))


def _decode(raw):
    state = json.loads(raw, object_pairs_hook=unique_keys)
    state["books"] = {key: testudo.Portfolio.model_validate_json(encode(portfolio))
                      for key, portfolio in state["books"].items()}
    return state


def serialize(state):
    return encode(dict(state, books={k: v.model_dump(mode="json") for k, v in state["books"].items()}))


def decision(reading):
    return dict(asdict(reading), session=str(reading.session), next_open=str(reading.next_open))


@dataclass(frozen=True)
class Verified:
    state: dict
    reading: aegis_max.Reading
    lineage: str
    # Only a fresh native reconstruction collects these in-memory proofs.
    comparisons: tuple | None = None
    pending: object | None = None

    def preview(self, account, *, expected_account, prior_exposure, multiplier, buying_power, bill_id):
        """Generate only an unapprovable execution preview from this exact research tip."""
        from . import aegis_max_execution

        portfolio = self.state["books"][books.MAIN]
        lookup = {x["sid"]: (key, x) for key, x in self.state["assets"].items()}
        marks, securities = {}, {}
        for lot in books.lots(portfolio.book):
            sid = lot.security_id
            key, x = lookup[sid]
            securities[sid] = books.row(x)
            marks[sid] = testudo_scaling.Mark(session=self.reading.session, symbol=x["ticker"],
                                               asset_id=UUID(key), raw_close=Decimal(str(x["raw"])))
        marks[BILL] = testudo_scaling.Mark(session=self.reading.session, symbol=BILL, asset_id=bill_id,
                                             raw_close=Decimal(str(self.state["context"]["bil_close"])))
        market = books.wc.Market(session=self.reading.session, securities=securities)
        nav = books.value(portfolio.book, {k: value[1] for k, value in lookup.items()})
        return aegis_max_execution.prepare(
            self.reading, portfolio, market, marks, account, expected_account=expected_account,
            shadow_nav=nav, prior_exposure=prior_exposure, multiplier=multiplier,
            buying_power=buying_power, lineage=self.lineage)


def _positions(state):
    return {k: [[v.slot, v.security_id, str(v.shares)] for v in p.book.holdings]
            for k, p in state["books"].items()}


def _ballot(controller, reading):
    votes = {str(h.start): h.affected for h in controller.helpers if h.prior > aegis_max.MATURITY}
    require(len(votes) == reading.voters and sum(votes.values()) == reading.affected)
    return votes


def _ordinary_audit(day, audit):
    require(type(audit) is list and all(row["rule"] in ("foreign-special", "unowned-window", "rename-warmup")
                                         for row in audit))


def _check_reviews(day, review, audit, lineage):
    if review is None:
        _ordinary_audit(day, audit)
    else:
        review.outcome(audit, digest(encode(audit)), lineage)


def restore(root, seed, anchor, controller, reading, receipts, observations, repair=True, *, predecessor=False,
            rebuilt=None):
    """Recompute the full controller path from accepted marks, including all elections."""
    pin = anchor
    expected = None
    history = root / "history"
    paths = sorted(history.glob("*.json"))
    comparisons = {}
    if rebuilt is not None:
        require(type(rebuilt) is Verified and rebuilt.comparisons and not repair and not predecessor)
        comparisons = {day: (entry, audit) for day, entry, audit in rebuilt.comparisons}
        require(len(comparisons) == len(rebuilt.comparisons) and list(comparisons) == sorted(comparisons))
    if predecessor:
        require(not repair and len(paths) >= 2)
        paths = paths[:-1]
    for path in paths:
        raw = read(path)
        row = json.loads(raw, object_pairs_hook=unique_keys)
        day = date.fromisoformat(path.stem)
        require(path.name == f"{day}.json" and row["session"] == str(day) and row["previous"] == pin
                and row["version"] == VERSION and row["receipt"] == receipts[day]
                and row["observation"] == observations[day])
        require({k: row[k] for k in ("cash_reviews",) if k in row}
                == aegis_cash.evidence(day, row["receipt"], row["observation"]))
        context = read(root / "context" / path.name)
        require(digest(context) == row["supplement"])
        lineage = digest(raw)
        review = aegis_reviewed.lookup(day)
        if review is not None:
            review.inputs(pin, receipts[day], observations[day], row["supplement"])
        if day in comparisons:
            from aegis_capture import daily

            audit = row.get("action_reviews")
            daily.audit(day, audit)
            require(review is None and comparisons.pop(day) == (lineage, digest(encode(audit))))
        else:
            _check_reviews(day, review, row.get("action_reviews", []), lineage)
        close = aegis_max.Close.model_validate_json(encode(row["close"]))
        require(close.session == day)
        reading = controller.advance(close)
        require(row["decision"] == decision(reading) and row["ballot"] == _ballot(controller, reading))
        pin = lineage
        expected = row["checkpoint"]
    cache = root / ("previous.gz" if predecessor else "latest.gz")
    if expected is None:
        require(not os.path.lexists(cache))
        state = unpack(seed)
    else:
        data = read(cache) if os.path.lexists(cache) else b""
        promote = data[:64] != pin.encode()
        if promote:
            # A crash between publication of the entry and promotion of the new cache.
            require(repair is True)
            data = read(root / "pending.gz")
            require(data[:64] == pin.encode())
        raw = gzip.decompress(data[64:])
        require(digest(raw) == expected)
        state = _decode(raw)
        require(row["positions"] == _positions(state))
    books.validate(state, controller)
    require(state["context"]["session"] == state["session"] and state["spy"][-1] == controller.index[-1])
    if rebuilt is not None:
        require(not comparisons and pin == rebuilt.lineage and reading == rebuilt.reading
                and serialize(state) == serialize(rebuilt.state))
        return Verified(state, reading, pin, rebuilt.comparisons, rebuilt.pending)
    if expected is not None and promote:
        write(cache, data, cache=True)
    return Verified(state, reading, pin)


def market_context(state, day, prices, yields):
    """Check the same retained market state before accepting a capture and on replay."""
    prior_market = aegis_market.State.model_validate_json(encode(state["context"]))
    context = aegis_market.advance(prior_market, prices, yields)
    require(context.state.session == day)
    return context


def _compare(tip, controller, context, reference, actual, close):
    """Compare all book state and return the independent decision and votes to verify."""
    baseline = deepcopy(controller)
    state, prior_close = books.advance(tip.state, baseline, reference, context)
    require(serialize(state) == actual and prior_close.model_dump_json() == close.model_dump_json())
    expected = baseline.advance(prior_close)
    books.validate(state, baseline)
    return decision(expected), _ballot(baseline, expected)


def _renames(state, cross):
    for key, current in sorted(cross.assets.items()):
        old = state["assets"].get(key)
        if old and old.get("cusip") is None and old["ticker"] != current["ticker"] and current["sid"] == key:
            yield dict(rule="rename-warmup", listing=key, prior=old["ticker"], current=current["ticker"])


def _advance(controller, state, close):
    reading = controller.advance(close)
    books.validate(state, controller)
    return reading, decision(reading), _ballot(controller, reading)


def screen(state, observation, previous, terms, *, unheld, controller=None, automatic=True):
    """Collector preflight and native replay use the same ordered screen."""
    try:
        cross, reference, rows = aegis_amendments.screen(state, observation, previous, terms, unheld=unheld)
    except PlanningRefused as error:
        if not automatic or error.reason not in ("TESTUDO_PRIOR_ACTION_CONFLICT", "TESTUDO_ANNOUNCEMENT_CONFLICT"):
            raise
        from aegis_capture import daily

        return (*daily.compare(state, observation, previous, terms, unheld, error, controller), True)
    _ordinary_audit(observation.receipt.session, rows)
    return cross, reference, rows, None, False


def transition(tip, controller, observation, previous, supplement, decode, *, unheld=None):
    """Rebuild a canonical close from inputs only. Only the caller's controller advances."""
    day = observation.receipt.session
    require(tip.reading.next_open == day and observation.receipt.version == "rc1-daily-1")
    context_digest = digest(supplement)
    review = aegis_reviewed.lookup(day)
    if review is not None:
        review.inputs(tip.lineage, observation.receipt_sha256, observation.digest, context_digest)
    prices, yields, *extra = decode(supplement, day, observation)
    require(len(extra) <= 1)
    context = market_context(tip.state, day, prices, yields)
    terms = extra[0] if extra else {}
    comparisons, pending = tip.comparisons, tip.pending
    automatic = False
    if review is None:
        cross, reference, audit, proof, automatic = screen(
            tip.state, observation, previous, terms, unheld=unheld, controller=controller,
            automatic=comparisons is not None and pending is None)
    else:
        cross, reference, audit, proof = review.compare(tip.state, observation, previous, terms, unheld=unheld)
        require((proof is not None) == isinstance(review, aegis_reviewed.SpinClose))
    if automatic or pending is not None:
        books.validate(tip.state, controller)
    state, close = books.advance(tip.state, controller, cross, context)
    if proof is not None:
        proof.check_tip(state)
    raw = serialize(state)
    audit.extend(_renames(tip.state, cross))
    if pending is not None:
        require(not audit and reference is None and proof is None)
        pending = pending.check(tip.state, state, observation, previous, terms, cross, controller)
    if automatic:
        from aegis_capture import daily

        daily.audit(day, audit)
        require(reference is not None)
    if reference is None:
        require(review is None)
        reading, result, ballot = _advance(controller, state, close)
    else:
        # Use the independent copy until the full entry has been verified.
        result, ballot = _compare(tip, controller, context, reference, raw, close)
        if automatic and proof is not None:
            daily.original(tip, controller, context, reference, raw, close, proof, (result, ballot))
            pending = daily.Pending.from_proof(proof, audit[-1])
    positions = _positions(state)
    entry = encode(dict(version=VERSION, session=str(day), previous=tip.lineage,
                        receipt=observation.receipt_sha256, observation=observation.digest,
                        supplement=context_digest, checkpoint=digest(raw), positions=positions,
                        ballot=ballot, rate_asof=str(context.rate_asof), rise_bp=context.rise_bp,
                        close=close.model_dump(mode="json"), decision=result,
                        **({"action_reviews": audit} if audit else {}),
                        **aegis_cash.evidence(day, observation.receipt_sha256, observation.digest)))
    lineage = digest(entry)
    if review is not None:
        review.outcome(audit, digest(encode(audit)), lineage)
    if automatic:
        comparisons += ((day, lineage, digest(encode(audit))),)
    if reference is not None:
        reading, actual, votes = _advance(controller, state, close)
        require((actual, votes) == (result, ballot))
    return Verified(state, reading, lineage, comparisons, pending), entry, raw


def append(root, tip, controller, observation, previous, supplement, decode, *, unheld=None):
    """Verify the entire close before publishing any decision or replacing the cache."""
    updated, entry, raw = transition(tip, controller, observation, previous, supplement, decode, unheld=unheld)
    day = updated.reading.session
    if os.path.lexists(root / "latest.gz"):
        prior = read(root / "latest.gz")
        require(prior[:64] == tip.lineage.encode() and gzip.decompress(prior[64:]) == serialize(tip.state))
        write(root / "previous.gz", prior, cache=True)
    write(root / "context" / f"{day}.json", supplement)
    packed = updated.lineage.encode() + gzip.compress(raw, compresslevel=3, mtime=0)
    write(root / "pending.gz", packed, cache=True)
    write(root / "history" / f"{day}.json", entry)
    write(root / "latest.gz", packed, cache=True)
    return updated
