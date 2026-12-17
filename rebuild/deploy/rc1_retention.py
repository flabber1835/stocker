"""Require earlier immutable journal rows to survive in a later PG16 export."""

from hashlib import sha256
import json
from struct import unpack

from deploy import rc1_database as database
from deploy.rc1_files import require


# Current balances and positions are checked against the simulation separately.
IMMUTABLE = (
    "stocker_rebuild.rc1_rehearsal", "stocker_rebuild.rc1_publication",
    "stocker_rebuild.open_preflight", "stocker_rebuild.sentinel_checkpoints", "stocker_rebuild.figi_inventory",
    "stocker_rebuild.figi_answers", "stocker_sim.closing_equity",
    "stocker_sim.opening_actions", "stocker_sim.action_ids", "stocker_sim.opening_lots",
    "stocker_sim.fills", "stocker_sim.rejections", "stocker_sim.order_ids",
)
# Simulated intents and dividend claims are append-only except for one field.
SETTLEMENT = {"stocker_rebuild.open_intents": "result", "stocker_sim.claims": "activity_id"}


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
        for field in fields:
            encoded = _read(stream, 4)
            length, = unpack("!i", encoded)
            require(length >= -1)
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
        yield digest.digest(), settled
    require(_read(stream, 2) == b"\xff\xff" and not stream.read(1))


def verify_history(previous, saved, candidate, current):
    """The ordered prior rows must form a subsequence even when new keys sort first."""
    for key in (*IMMUTABLE, *SETTLEMENT):
        old = saved.journals["planning"].tables[key]
        new = current.journals["planning"].tables[key]
        if old == new:
            continue
        require(new.rows > old.rows or key in SETTLEMENT and new.rows == old.rows)
        name = f"planning.{key}.bin"
        with database._binary(previous / name) as before, database._binary(candidate / name) as after:
            prior = _rows(before, key, old.rows)
            wanted = next(prior, None)
            for identity, settled in _rows(after, key, new.rows):
                if wanted and identity == wanted[0]:
                    require(wanted[1] is None or wanted[1] == settled)
                    wanted = next(prior, None)
            require(wanted is None)
