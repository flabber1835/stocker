"""Offline comparison only. Appended after difference.py in the held guest."""

if __package__:
    from .difference import _action_fields, _action_rows, _action_scope


def _rate_require(ok):
    if not ok:
        raise ValueError("Unverified rate evidence")


def _rate_ownership(snapshot, sid):
    """Prove a pre-ex close holding. Buying on the ex-date alone is inconclusive."""
    from datetime import date
    from hashlib import sha256
    from io import BytesIO
    from zipfile import ZipFile
    import numpy as np
    from deploy import aegis_ownership as proof

    try:
        data = snapshot.read_bytes()
        ex = date(2026, 12, 21)
        _rate_require(sha256(data).hexdigest() == proof.aegis_max.FROZEN
                      and proof.START < ex <= proof.aegis_max.BOUNDARY and proof._id(sid))
        with ZipFile(BytesIO(data)) as archive:
            # The existing absence proof verifies the ticker, calendar, complete
            # roster and both windows. It can stop on an ex-date-only purchase.
            if proof._absent(archive, ex, sid, "ESLT"):
                return "NO"
            sessions = archive.read("books/sessions.txt").decode().splitlines()
            prior = sessions.index(str(ex)) - 1
            _rate_require(prior >= 0)
            with (np.load(BytesIO(archive.read("books/held.npz")), allow_pickle=False) as ids,
                  np.load(BytesIO(archive.read("books/qty.npz")), allow_pickle=False) as quantities):
                for start, (first, last) in proof._coverage(archive, sessions).items():
                    if first <= prior <= last:
                        names, shares = ids[start], quantities[start]
                        _rate_require(names.shape == shares.shape == (last - first + 1, 20)
                                      and names.dtype == "<u2" and shares.dtype == "<f8")
                        row = prior - first
                        owned = shares[row][names[row] == int(sid)]
                        if len(owned) == 1 and np.isfinite(owned[0]) and owned[0] > 0:
                            return "YES"
    except Exception:
        return "UNKNOWN"
    return "UNKNOWN"


def _rate_event(error, previous, current):
    from datetime import date
    from stocker_batch import aegis_actions, rc1_actions

    scope = _action_scope(error)
    _rate_require(scope["session"] == date(2026, 12, 30) and "ESLT" in scope["names"])
    before, after = map(scope["records"], (scope["previous"], scope["actions"]))
    ((kind, event), old), = _action_rows(scope["previous"], before - after).items()
    changed = _action_rows(scope["actions"], after - before)
    _rate_require(kind == "cash_dividends" and changed.keys() == {(kind, event)})
    new = changed[kind, event]
    _rate_require(_action_fields(kind, old, new) == "rate" and old.get("currency") in (None, "USD"))
    ex = date(2026, 12, 21)
    for capture, row in ((previous, old), (current, new)):
        # Bind the actual comparison, including any projection, to both
        # original provider records. Never report a projected amount.
        (family, raw), = [(k, r) for k, rows in capture.groups.items()
                          for r in rows if r.get("id") == event]
        _rate_require(family == kind and rc1_actions.fingerprint(kind, raw) == rc1_actions.fingerprint(kind, row)
                      and row["ex_date"] == str(ex))
        aegis_actions._payment(dict(ticker="ESLT", cusip=row["cusip"]), ex, row)
        amount = row["rate"]
        _rate_require(amount.adjusted() <= 7 and amount.as_tuple().exponent >= -18)
    return old, new


def _rate_exposure(state, previous, record, terms, code, snapshot):
    from stocker_batch.aegis_books import lots

    (key, asset), = [(k, v) for k, v in state["assets"].items() if v["ticker"] == "ESLT"]
    sid = asset["sid"]
    _rate_require(asset.get("cusip") in (None, code) and key not in state.get("identities", {}))
    codes = terms.get("cusips") or {}
    for uid, confirmed in codes.items():
        _rate_require((uid == key) == (confirmed == code))
    for group in (state["assets"], state.get("identities", {})):
        for uid, other in group.items():
            if uid != key:
                _rate_require(other["ticker"] != "ESLT" and other["sid"] != sid and other.get("cusip") != code)
    for observation in previous, record:
        (uid, item), = [(k, v) for k, v in observation.eligible.items() if v.asset.ticker == "ESLT"]
        _rate_require(str(uid) == key and item.decision.status == "eligible" and all(asset["figi"])
                      and asset["figi"] == [item.decision.composite, item.decision.share_class])
    books = [p.book for p in state["books"].values()]
    _rate_require(sid in state["prices"] or any(l.security_id == sid for b in books for l in lots(b)))
    pending = (any(c.security_id == sid for b in books for c in b.claims)
               or any(r["sid"] == sid for r in state.get("receivables", {}).values()))
    linked = (code in (asset.get("cusip"), codes.get(key))
              and not {"issuer_conflict", "issuer_successor"}.intersection(asset)
              and "ESLT" not in (terms.get("completed") or {}))
    ownership = _rate_ownership(snapshot, sid) if linked else "UNKNOWN"
    return ownership, "YES" if pending else "NO"


def _rate_load(folder, day):
    import gzip
    from aegis_backup import archive_days
    from stocker_batch import testudo_evidence

    row, context = archive_days._read(folder, day)
    return testudo_evidence._decode(*row[:3], gzip.decompress(row[3])), context


def _rate_review(shared, pins, frame, root, digest):
    from datetime import date, timedelta
    from functools import partial
    import json
    from aegis_backup import archive, archive_commit, archive_store, envelope
    from deploy import aegis_context, aegis_ownership
    from stocker_batch import aegis_amendments, aegis_journal as log
    from stocker_batch.json_fields import unique_keys
    from stocker_batch.planning import PlanningRefused, closing_calendar

    prior, day = date(2026, 12, 30), date(2026, 12, 31)
    envelope._private(frame)
    _rate_require(pins.keys() == {"close", "shared_sha256", "lineage"} and pins["close"] == str(prior)
                  and envelope.frame_digest(frame) == archive_store.pin(digest))
    record, context = _rate_load(frame, day)
    close = closing_calendar(day).session_close(day).to_pydatetime()
    _rate_require(record.receipt.captured_at >= close + timedelta(minutes=45)
                  and json.loads(context, object_pairs_hook=unique_keys)["schema"] == "aegis-context/5")
    market, yields, terms = aegis_context.decode(context, day, record)
    held, source = root / "held", root / "previous"
    sha, lineage = pins["shared_sha256"], pins["lineage"]
    _, days = archive_commit.references(shared, sha, lineage)
    result = archive.restore(shared, sha, lineage, retain=held)
    _rate_require(result["status"] == "retained" and result["recovery_hold"] is True
                  and result["trading_enabled"] is False and result["voters"] == 60
                  and all(result[k] == v for k, v in pins.items()))
    checkpoint = log.read(held / "replay/latest.gz")
    _rate_require(checkpoint[:64] == lineage.encode())
    state = log.unpack(checkpoint[64:])
    _rate_require(state["session"] == state["context"]["session"] == str(prior)
                  and len(state["books"]) == result["books"] >= 60)
    archive_store.open_into(shared, days[prior], source)
    previous, _ = _rate_load(source, prior)
    log.market_context(state, day, market, yields)
    snapshot = held / "epoch/snapshot.zip"
    unheld = partial(aegis_ownership.proof, snapshot, held / "replay", state, lineage=lineage)
    try:
        aegis_amendments.screen(state, record, previous.actions, terms, unheld=unheld)
    except PlanningRefused as error:
        old, new = _rate_event(error, previous.actions, record.actions)
    else:
        raise ValueError("Missing rate conflict")
    ownership, claims = _rate_exposure(state, previous, record, terms, old["cusip"], snapshot)
    change = "EQUAL" if old["rate"] == new["rate"] else "CHANGED"
    return "|".join(("R540", format(old["rate"], "f"), format(new["rate"], "f"),
                     old.get("currency") or "XXX", old["payable_date"], change, ownership, claims))


def review(shared, pins, frame, root, digest):
    try:
        return _rate_review(shared, pins, frame, root, digest)
    except Exception:
        raise ValueError("Unverified rate evidence") from None
