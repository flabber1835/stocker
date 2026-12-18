"""Require earlier immutable journal rows to survive in a later PG16 export."""

from codecs import getincrementaldecoder
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
from struct import unpack

from deploy import rc1_database as database
from deploy.rc1_files import require
from stocker_batch.alpaca_paper import REPLACEMENT_STATES
from stocker_batch.paper_orders import TERMINAL_BROKER_STATES


# Current balances and positions are checked against the simulation separately.
IMMUTABLE = (
    "stocker_rebuild.close_runs", "stocker_rebuild.alpaca_rejected_captures",
    "stocker_rebuild.rc1_rehearsal", "stocker_rebuild.rc1_publication",
    "stocker_rebuild.open_preflight", "stocker_rebuild.sentinel_checkpoints", "stocker_rebuild.figi_inventory",
    "stocker_rebuild.figi_answers", "stocker_sim.closing_equity",
    "stocker_sim.opening_actions", "stocker_sim.action_ids", "stocker_sim.opening_lots",
    "stocker_sim.fills", "stocker_sim.rejections", "stocker_sim.order_ids",
)
# Simulated intents and dividend claims are append-only except for one field.
SETTLEMENT = {"stocker_rebuild.open_intents": "result", "stocker_sim.claims": "activity_id"}

DISPUTES = "stocker_rebuild.plan_disputes"
REVIEW = ("reviewed_at", "decision", "evidence")
APPROVALS = "stocker_rebuild.paper_plan_approvals"
ATTESTATION = ("rc1_verified_at", "rc1_review", "rc1_cash_digest")
INTENTS = "stocker_rebuild.open_intents"
PAPER_FIXED = tuple(key for key in database.TABLES["paper"] if key not in (DISPUTES, APPROVALS, INTENTS))


def _review(stream, field, length, digest):
    if field == "reviewed_at":
        require(length == 8)
        digest.update(_read(stream, length))
        return
    if field == "decision":
        require(length in (6, 16))
        value = _read(stream, length)
        require(value in (b"confirm-original", b"retire"))
        digest.update(value)
        return
    decoder = getincrementaldecoder("utf-8")()
    present = False
    while length > 0:
        chunk = _read(stream, min(length, 1024 * 1024))
        digest.update(chunk)
        length -= len(chunk)
        present |= bool(decoder.decode(chunk, final=not length).strip())
    require(present)


def _read(stream, size):
    data = stream.read(size)
    require(len(data) == size)
    return data


def _hash_field(stream, digest, encoded, length):
    digest.update(encoded)
    while length > 0:
        data = _read(stream, min(length, 1024 * 1024))
        digest.update(data)
        length -= len(data)


def _rows(stream, name, key, count):
    """Hash exact binary COPY rows, including NULL and field lengths, in bounded memory."""
    require(_read(stream, 19) == b"PGCOPY\n\xff\r\n\0" + bytes(8))
    fields = database.TABLES[name][key][1].split()
    for _ in range(count):
        require(unpack("!h", _read(stream, 2))[0] == len(fields))
        digest = sha256()
        settled = None
        review = sha256()
        reviewed = 0
        timestamp = False
        for field in fields:
            encoded = _read(stream, 4)
            length, = unpack("!i", encoded)
            require(length >= -1)
            if key == APPROVALS and field in ATTESTATION:
                # An automatic attestation is cleared before repeating the
                # check. A manual review freezes its timestamp and proof.
                if length != -1:
                    if field == "rc1_verified_at":
                        require(length == 8)
                        timestamp = True
                    reviewed += 1
                    _hash_field(stream, review, encoded, length)
                continue
            if key == DISPUTES and field in REVIEW:
                if length != -1:
                    reviewed += 1
                    review.update(encoded)
                    _review(stream, field, length, review)
                continue
            if field == SETTLEMENT.get(key):
                # PostgreSQL binary jsonb is a version byte followed by JSON.
                if length != -1:
                    require(length <= 1024 * 1024)
                    value = _read(stream, length)
                    if field == "result":
                        require(value[:1] == b"\x01")
                        if name == "planning" and json.loads(value[1:])["status"] == "unknown":
                            continue
                    settled = value
                continue
            _hash_field(stream, digest, encoded, length)
        if key == APPROVALS:
            require(reviewed in (int(timestamp), len(ATTESTATION)))
            if reviewed == 1:
                reviewed = 0  # Only the automatic timestamp may stand alone.
        else:
            require(reviewed in (0, len(REVIEW)))
        yield digest.digest(), review.digest() if reviewed else settled
    require(_read(stream, 2) == b"\xff\xff" and not stream.read(1))


def _paper_result(old, new):
    before, after = json.loads(old[1:]), json.loads(new[1:])
    require(before["status"] == "unknown" and before.get("broker_status") not in REPLACEMENT_STATES)
    # A lookup may change status, add evidence and increase a partial fill.
    # Keep every original order term, including cash observed before a buy.
    evolving = {"status", "reason", "broker_status", "filled_shares", "fill_price", "remaining_shares"}
    for field, value in before.items():
        if field not in evolving:
            require(field in after and after[field] == value)
    if before.get("broker_status") in TERMINAL_BROKER_STATES:
        for field in ("broker_status", "filled_shares", "fill_price", "filled_at"):
            require(before.get(field) == after.get(field))
        return
    if "filled_shares" in before:
        prior = Decimal(before["filled_shares"])
        current = Decimal(after.get("filled_shares", "0"))
        require(current >= prior and (current > prior or before["fill_price"] == after["fill_price"]))
        if current > prior:
            require(Fraction(current) * Fraction(Decimal(after["fill_price"]))
                    > Fraction(prior) * Fraction(Decimal(before["fill_price"])))


def _journal(name, previous, saved, candidate, current, immutable, mutable):
    """The ordered prior rows must form a subsequence even when new keys sort first."""
    prior_journal = saved.journals[name]
    candidate_journal = current.journals[name]
    require((candidate_journal.last_value, candidate_journal.is_called)
            >= (prior_journal.last_value, prior_journal.is_called))
    for key in (*immutable, *mutable, DISPUTES):
        old = prior_journal.tables[key]
        new = candidate_journal.tables[key]
        if old == new:
            continue
        require(new.rows > old.rows or key not in immutable and new.rows == old.rows)
        path = f"{name}.{key}.bin"
        with database._binary(previous / path) as before, database._binary(candidate / path) as after:
            prior = _rows(before, name, key, old.rows)
            wanted = next(prior, None)
            for identity, settled in _rows(after, name, key, new.rows):
                if wanted and identity == wanted[0]:
                    if wanted[1] is not None and wanted[1] != settled:
                        require(name == "paper" and key == INTENTS and settled is not None)
                        _paper_result(wanted[1], settled)
                    wanted = next(prior, None)
            require(wanted is None)


def verify_history(previous, saved, candidate, current):
    if saved.paper_account is not None:
        require(saved.paper_account == current.paper_account)
        _journal("paper", previous, saved, candidate, current, PAPER_FIXED, (INTENTS, APPROVALS))
    _journal("planning", previous, saved, candidate, current, IMMUTABLE, SETTLEMENT)
