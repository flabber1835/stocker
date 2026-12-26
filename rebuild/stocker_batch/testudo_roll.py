"""Atomic, consecutive closes for the isolated Testudo shadow."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
import gzip
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter

from . import ranking, rc1_actions, rc1_collect, rc1_daily, rc1_panel
from . import testudo_batch as batch, testudo_collection as source, testudo_daily as daily
from . import testudo_registry as registry
from . import testudo_ingest, testudo_repair
from .planning import PlanningRefused
from .alpaca_data import action_window
from .json_fields import unique_keys
from .postgres import canonical_json
from .ranking_window import LOOKBACK

_LINKS = TypeAdapter(dict[UUID, source.Link])


def _check(condition):
    if not condition:
        raise ValueError("Testudo rolling input mismatch")


@dataclass(frozen=True, repr=False)
class Saved:
    tip: daily.Saved
    history: bytes | None
    links: bytes
    boundary: bytes
    origin: str

    @property
    def checkpoint(self):
        return canonical_json(dict(identity=self.origin, tip=self.tip.key, close=str(self.tip.state.signals.session)))


def _digest(candidate, saved, raw_hash=None):
    if raw_hash is None:
        raw_hash = sha256(saved.history).digest()
    return sha256(b"testudo-roll/1" + bytes.fromhex(candidate) + sha256(saved.checkpoint).digest()
                  + raw_hash + sha256(saved.links).digest() + sha256(saved.boundary).digest()).digest()


def _proof(candidate, saved, raw_hash, packed_hash):
    original = _digest(candidate, saved, raw_hash)
    return original + raw_hash + sha256(b"testudo-packed/1" + original + packed_hash).digest()


def _save(db, origin, candidate, tip, panel, links, boundary):
    raw = batch._HISTORY.dump_json(rc1_panel.History(panel.catalog, panel.series, panel.spy), warnings="error")
    saved = Saved(tip, raw, _LINKS.dump_json(links, warnings="error"), boundary, origin)
    packed = gzip.compress(raw, compresslevel=1, mtime=0)
    proof = _proof(candidate, saved, sha256(raw).digest(), sha256(packed).digest())
    db.execute("""INSERT INTO testudo_research.daily_inputs VALUES (true,%s,%s,%s,%s,%s)
        ON CONFLICT (singleton) DO UPDATE SET tip=excluded.tip, history=excluded.history,
        links=excluded.links, boundary=excluded.boundary, digest=excluded.digest""",
               (tip.key, packed, saved.links, boundary, proof))
    return saved


def initialize(db, checkpoint: bytes, tape: bytes, history: rc1_panel.History, links: dict[UUID, source.Link],
               boundary: rc1_actions.Capture, qualification: bytes, comparison: bytes, *, candidate: str) -> Saved:
    """Import only the separately pinned qualification. Never invoked on restart."""
    proof, review = (json.loads(raw, object_pairs_hook=unique_keys) for raw in (qualification, comparison))
    day = date.fromisoformat(proof["session"])
    _check(sha256(qualification).hexdigest() == candidate and proof["schema"] == "testudo-candidate/1"
           and proof["trading_authorized"] is False and sha256(tape).hexdigest() == proof["market"]
           and sha256(comparison).hexdigest() == proof["comparison"] and review["session"] == str(day)
           and review["expected_sha256"] == proof["snapshot"] and history.catalog is None
           and review["history_sha256"] == batch.history_digest(history)
           and review["links_sha256"] == source.link_digest(links)
           and review["boundary_sha256"] == source.boundary_digest(day, boundary))
    raw = json.dumps(dict(session=str(day), groups=boundary.groups), default=rc1_actions._encode).encode()
    with db.transaction():
        tip = daily.initialize(db, checkpoint, approved_sha256=proof["snapshot"])
        market = daily.Tape.model_validate_json(tape).market
        _check(market.session == tip.state.signals.session == day
               and ranking.durable_leadership(market.securities) == tip.state.portfolio.book.history[-1].order)
        db.execute("""CREATE TABLE testudo_research.daily_inputs (
            singleton boolean PRIMARY KEY CHECK(singleton), tip text NOT NULL REFERENCES testudo_research.closes(key),
            history bytea NOT NULL, links bytea NOT NULL, boundary bytea NOT NULL, digest bytea NOT NULL)""")
        return _save(db, tip.key, candidate, tip, history, links, raw)


def _read_tip(db, tip, origin, candidate, *, compact=False):
    row = db.execute("""
        SELECT CASE WHEN %s AND octet_length(digest)=96 THEN sha256(history) ELSE history END,
               links, boundary, digest FROM testudo_research.daily_inputs WHERE tip=%s
    """, (compact, tip.key)).fetchone()
    _check(row is not None)
    packed, links, boundary, digest = row
    _check(len(digest) in (32, 96))
    if compact and len(digest) == 96:
        saved = Saved(tip, None, links, boundary, origin)
        _check(_proof(candidate, saved, digest[32:64], packed) == digest)
    else:
        raw = gzip.decompress(packed)
        saved = Saved(tip, raw, links, boundary, origin)
        if len(digest) == 32:
            _check(_digest(candidate, saved) == digest)
        else:
            _check(_proof(candidate, saved, sha256(raw).digest(), sha256(packed).digest()) == digest)
    return saved


def read(db, *, origin: str, candidate: str, compact=False) -> Saved:
    with db.transaction():
        tip = daily.resume(db, origin=origin)
        return _read_tip(db, tip, origin, candidate, compact=compact)


def verify_export(db, candidate, saved):
    """Recheck the supplied uncompressed export against the same journal snapshot."""
    checked = _read_tip(db, saved.tip, saved.origin, candidate, compact=True)
    _check((checked.links, checked.boundary) == (saved.links, saved.boundary))
    _check(db.execute("""SELECT substring(digest FROM 1 FOR 32) FROM testudo_research.daily_inputs
                        WHERE tip=%s""", (saved.tip.key,)).fetchone() == (_digest(candidate, saved),))


def _current(links, eligible):
    result = {}
    for key, entry in eligible.items():
        pair = (entry.decision.composite, entry.decision.share_class)
        if key in links:
            _check(links[key].asset == entry.asset and links[key].figi in (None, pair))
            result[key] = links[key].model_copy(update={"figi": pair})
        else:
            result[key] = source.Link(asset=entry.asset, security_id=str(key),
                                      issuer_id=registry.UNKNOWN + str(key), figi=pair)
    return result


def _update(data, links, previous=None):
    with localcontext() as ctx:
        ctx.prec = 64
        for key, link in links.items():
            unresolved = link.issuer_id.startswith(registry.UNKNOWN)
            _check(not unresolved or link.security_id not in data.tape.market.securities)
            decision = data.panel.catalog.entries[key].decision
            _check(link.figi == (decision.composite, decision.share_class))
            row = data.panel.series[key]
            bar = row.bars[-1]
            value = Decimal(str(bar.signal_close)) * link.signal_scale if bar and bar.signal_close else None
            threshold = row.bars[-(LOOKBACK + 1 - 20)]
            near = unresolved and threshold is not None and row.valid_from <= threshold.session
            links[key] = link.model_copy(update=dict(previous_signal=value, near_ranking=near,
                                                     outstanding=(data.outstanding or {}).get(key, ())))
    for key, link in (previous or {}).items():
        if key not in links:
            links[key] = link.model_copy(update=dict(previous_signal=None, outstanding=(), near_ranking=False))
    if data is not None and data.outstanding is not None:
        source.watch_unheld(data, links, previous or {})
    return links


def identity_warnings(saved):
    links = _LINKS.validate_json(saved.links).values()
    alerts = []
    if any(link.outstanding and not link.cusip for link in links):
        alerts.append("TESTUDO_DIVIDEND_IDENTITY_MISSING")
    if any(link.near_ranking for link in links):
        alerts.append("TESTUDO_ISSUER_UNRESOLVED")
    return tuple(alerts)


def _receipt(root, day, observation):
    if observation is None:
        return sha256(rc1_daily._receipt_bytes(root, day)).digest()
    _check(observation.receipt.session == day)
    path = rc1_daily.receipt_path(root, day)
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        _check(not path.is_symlink() and rc1_daily._receipt_bytes(root, day) == observation.receipt_bytes)
    return bytes.fromhex(observation.receipt_sha256)


def _prior(saved, root, observation=None):
    session = saved.tip.state.signals.session
    info = json.loads(saved.boundary, object_hook=rc1_actions._decode)
    _check(info["session"] == str(session))
    if saved.tip.key == saved.origin:
        boundary = rc1_actions.Capture(*action_window(session, session), info["groups"])
        return dict(boundary=boundary, boundary_sha256=source.boundary_digest(session, boundary))
    proof = bytes.fromhex(info["receipt"])
    _check(_receipt(root, session, observation) == proof)
    return dict(prior_receipt=proof, prior_observation=observation)


def _selection(collector, captures, saved, day, observation, approval):
    proof = _receipt(captures, day, observation)
    if observation is None:
        _check(collector is not None)
        testudo_repair.require_approval(collector, captures, close=saved.tip.state.signals.session,
                                       predecessor=saved.tip.key, day=day, receipt=proof,
                                       approval_sha256=approval)
        with collector.transaction():
            return proof, rc1_collect.inventory(collector, day)[1]
    if observation.receipt.version == "rc1-daily-recovered-1":
        if not approval or observation.approval_sha256 != approval or observation.predecessor != saved.tip.key:
            raise PlanningRefused("TESTUDO_OWNER_REVIEW_REQUIRED", "Check the reviewed recovery predecessor")
    elif approval is not None:
        raise ValueError("unexpected Testudo review for a native receipt")
    return proof, observation.eligible


def advance(db, collector, captures: Path, *, origin: str, candidate: str, due: date,
            review: bytes | None = None, review_sha256: str | None = None,
            recovery_sha256: str | None = None) -> date:
    """Advance at most one session. Caller may retry until current, never jump over a gap."""
    _check(collector is None or (collector is not db and collector.read_only is True and collector.autocommit))
    with daily.writer(db, origin=origin) as (tip, append_verified):
        saved = _read_tip(db, tip, origin, candidate)
        prior = saved.tip.state
        day = prior.decision.next_open
        earlier = None if tip.key == origin else testudo_ingest.lookup(db, prior.signals.session)
        evidence = _prior(saved, captures, earlier)
        if prior.signals.session == due:
            return due
        _check(day <= due)
        observation = testudo_ingest.lookup(db, day)
        if observation is None and testudo_ingest._installed(db):
            raw = rc1_daily._receipt_bytes(captures, day)
            if rc1_daily.Receipt.model_validate_json(raw).version == "rc1-daily-recovered-1":
                raise PlanningRefused("TESTUDO_OWNER_REVIEW_REQUIRED", "Enroll the reviewed recovery first")
            raise PlanningRefused("TESTUDO_EVIDENCE_CONFLICT", "Import the complete observation before advancing")
        proof, eligible = _selection(collector, captures, saved, day, observation, recovery_sha256)
        previous = _LINKS.validate_json(saved.links)
        links = _current(previous, eligible)
        if review is not None or review_sha256 is not None:
            _check(review is not None and review_sha256 is not None)
            links = registry.supplement(links, previous, saved.tip.key, day, review, review_sha256)
        history = batch._HISTORY.validate_json(saved.history)
        data = source.retained(collector, captures, prior, history, links, pinned=source.link_digest(links),
                               receipt=proof, rolling=True, observation=observation, **evidence)
        updated = _update(data, links, previous)
        tip = append_verified(data.tape.model_dump_json().encode(), predecessor=saved.tip.key)
        _check(tip.state.signals.session == day)
        raw = canonical_json(dict(session=str(day), receipt=proof.hex()))
        _save(db, origin, candidate, tip, data.panel, updated, raw)
        return day
