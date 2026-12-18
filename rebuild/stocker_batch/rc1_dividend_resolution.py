"""Prospective confirmation only. Never use an estimate or broker activity."""

from datetime import date, datetime, timezone
from fractions import Fraction

from pydantic import Field

from .planning import Contract
from .rc1_depositary import History, payments
from .v3_pending import Digest, Notice, Release, invalid


class Witness(Contract):
    received: str
    approval: Digest
    body: str = Field(min_length=1, max_length=4 * 1024 * 1024)

    def history(self, seconds):
        try:
            received = datetime.fromisoformat(self.received)
            if received.tzinfo != timezone.utc or received > datetime.fromtimestamp(seconds, timezone.utc):
                raise invalid()
            return History(self.body.encode("utf-8"), self.received, self.approval)
        except (ValueError, OverflowError, OSError):
            raise invalid() from None


def gross_match(final, observations):
    """Require an exact one-to-one match, including dates, with no competing net explanation."""
    gross = {(p.payable, p.gross) for p in final}
    net = {(p.payable, p.net) for p in final if p.net != p.gross}
    terms = [(day, Fraction(rate)) for day, rate in observations]
    return bool(gross and len(gross) == len(final) == len(terms) and gross == set(terms) and gross.isdisjoint(net))


def resolve(notice: Notice, history: History, session: date) -> Release | None:
    """Full evidence is mandatory for a value. An unresolved amount is not an error."""
    if session <= notice.ex:
        return None
    final = payments(history, notice.cusip, notice.ex)
    if not notice.confirmed_price or not final or any(p.status != "Final" for p in final):
        return None
    known = max(p.announced for p in final)
    if known >= session or not gross_match(final, ((s.payable, s.rate) for s in notice.sources)):
        return None
    return Release(security_id=notice.security_id, ex=notice.ex, origin=notice.digest(),
                   proof=history.approval, per_share=notice.total(), known=known)


def confirmed(rights, witnesses: dict[str, Witness], session, seconds):
    """Return reproducible events and only the approvals that justified a release."""
    from . import rc1_daily, rc1_formation_inputs

    if not witnesses:
        return (), {}
    stamp = datetime.fromtimestamp(seconds, timezone.utc)
    rc1_daily._ready(session, stamp)
    if stamp > rc1_formation_inputs.now() or not witnesses.keys() <= {right.notice.cusip for right in rights}:
        raise invalid()
    used, result = {}, []
    for right in rights:
        notice = right.notice
        proof = witnesses.get(notice.cusip)
        if proof is not None:
            event = resolve(notice, proof.history(seconds), session)
            if event is not None:
                result.append(event)
                used[notice.cusip] = proof
    return tuple(result), used
