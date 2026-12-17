"""Require earlier immutable journal rows to survive in a later PG16 export."""

from codecs import getincrementaldecoder
from hashlib import sha256
import json
from struct import unpack

from deploy import rc1_database as database
from deploy.rc1_files import require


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


def _rows(stream, key, count):
    """Hash exact binary COPY rows, including NULL and field lengths, in bounded memory."""
    require(_read(stream, 19) == b"PGCOPY\n\xff\r\n\0" + bytes(8))
    fields = database.TABLES["planning"][key][1].split()
    for _ in range(count):
        require(unpack("!h", _read(stream, 2))[0] == len(fields))
        digest = sha256()
        settled = None
        review = sha256()
        reviewed = 0
        for field in fields:
            encoded = _read(stream, 4)
            length, = unpack("!i", encoded)
            require(length >= -1)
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
                        if json.loads(value[1:])["status"] == "unknown":
                            continue
                    settled = value
                continue
            digest.update(encoded)
            while length > 0:
                data = _read(stream, min(length, 1024 * 1024))
                digest.update(data)
                length -= len(data)
        require(reviewed in (0, len(REVIEW)))
        yield digest.digest(), review.digest() if reviewed else settled
    require(_read(stream, 2) == b"\xff\xff" and not stream.read(1))


def verify_history(previous, saved, candidate, current):
    """The ordered prior rows must form a subsequence even when new keys sort first."""
    prior_journal = saved.journals["planning"]
    candidate_journal = current.journals["planning"]
    require((candidate_journal.last_value, candidate_journal.is_called)
            >= (prior_journal.last_value, prior_journal.is_called))
    for key in (*IMMUTABLE, *SETTLEMENT, DISPUTES):
        old = prior_journal.tables[key]
        new = candidate_journal.tables[key]
        if old == new:
            continue
        require(new.rows > old.rows or key not in IMMUTABLE and new.rows == old.rows)
        name = f"planning.{key}.bin"
        with database._binary(previous / name) as before, database._binary(candidate / name) as after:
            prior = _rows(before, key, old.rows)
            wanted = next(prior, None)
            for identity, settled in _rows(after, key, new.rows):
                if wanted and identity == wanted[0]:
                    require(wanted[1] is None or wanted[1] == settled)
                    wanted = next(prior, None)
            require(wanted is None)
