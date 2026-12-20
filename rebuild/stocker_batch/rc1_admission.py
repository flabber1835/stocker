"""Execution-only company reservations for RC1. No broker or provider calls."""

from datetime import date
import os
from pathlib import Path

from . import figi, rc1_issuer_cache as cache, rc1_issuer_reference as reference
from .alpaca_paper import PaperReadBlocked
from .planning import PlanningRefused
from .v3_allocation import BILL


def _reference():
    captures = Path(os.getenv("STOCKER_RC1_DIRECTORY", ""))
    if not captures.is_absolute() or captures.name != "captures" or ".." in captures.parts:
        raise PlanningRefused("RC1_ISSUER_REFERENCE_INVALID", "Check the private RC1 state directory")
    return cache.read(captures.parent)


def _equities(account):
    return set(account["balances"]) - {BILL}


def _new(account, legs):
    return [leg["symbol"] for leg in legs if "notional" in leg and leg["symbol"] != BILL
            and leg["symbol"] not in account["balances"]]


def _resolve(snapshot, account, instruments, names):
    now = reference._now()
    observed = snapshot.observed.astimezone(cache.MARKET).date()
    bindings = {}
    for name in sorted(names):
        item = instruments.get(name)
        if not item:
            raise reference._unresolved()
        asset, decision, since = item
        if (asset.ticker != name or str(asset.asset_id) != account["assets"][name]
                or observed < since):
            raise reference._unresolved()
        issuer = snapshot.resolve(asset, decision, now)
        bindings[name] = dict(asset=asset.model_dump(mode="json"), decision=decision.model_dump(mode="json"),
                              since=str(since), issuer=issuer)
    return bindings


def admit(proposal, instruments, missing, continuing):
    """Build evidence before the proposal is hashed. Never rescale another leg."""
    account, legs = proposal["account"], proposal["legs"]
    candidates = _new(account, legs)
    inherited = account.get("migration") is not None and bool(_equities(account))
    if not candidates and not missing and not inherited:
        return
    omitted = {s: uid for s, uid in missing.items() if s in continuing}
    proof = dict(version=1, previous=missing, omitted=omitted, withheld=[])
    if candidates or inherited:
        snapshot = _reference()
        held = _equities(account)
        bindings = _resolve(snapshot, account, instruments, held.union(candidates))
        proof.update(digest=snapshot.digest, observed=snapshot.observed.isoformat(), bindings=bindings)
        reserved = {bindings[s]["issuer"]: s for s in sorted(held)}
        if inherited and len(reserved) != len(held):
            raise PlanningRefused("RC1_MIGRATION_DUPLICATE_ISSUER", "Review the existing share classes")
        allowed = []
        for leg in legs:
            name = leg["symbol"]
            if name in candidates:
                issuer = bindings[name]["issuer"]
                if issuer in reserved:
                    proof["withheld"].append(dict(leg=leg, conflict=reserved[issuer], issuer=issuer))
                    omitted[name] = leg["asset_id"]
                    continue
                reserved[issuer] = name
                omitted.pop(name, None)
            allowed.append(leg)
        proposal["legs"] = allowed
    proposal["issuer_admission"] = proof


def summary(proposal):
    proof = proposal.get("issuer_admission", {})
    return dict(issuer_omissions=sorted(proof["omitted"])) if proof.get("omitted") else {}


def _blocked():
    return PaperReadBlocked("RC1_ISSUER_ADMISSION_MISMATCH")


def validate(proposal):
    """Recheck current authority for a new purchase, never for historic receipt lookup."""
    account = proposal["account"]
    candidates = _new(account, proposal["legs"])
    inherited = account.get("migration") is not None and bool(_equities(account))
    if not candidates and not inherited and not proposal.get("issuer_admission", {}).get("withheld"):
        return {}
    try:
        proof = proposal["issuer_admission"]
        snapshot = _reference()
        if (proof["version"] != 1 or snapshot.digest != proof["digest"]
                or snapshot.observed.isoformat() != proof["observed"]):
            raise _blocked()
        stored = proof["bindings"]
        instruments = {s: (figi.Identity.model_validate(v["asset"]), figi.Decision.model_validate(v["decision"]),
                           date.fromisoformat(v["since"])) for s, v in stored.items()}
        held = _equities(account)
        names = held.union(candidates, (w["leg"]["symbol"] for w in proof["withheld"]))
        bindings = _resolve(snapshot, account, instruments, names)
        if bindings != stored:
            raise _blocked()
        issuers = {s: v["issuer"] for s, v in bindings.items()}
        for row in proof["withheld"]:
            leg, other = row["leg"], row["conflict"]
            name = leg["symbol"]
            if (other not in held.union(candidates) or name in held.union(candidates)
                    or issuers[name] != row["issuer"] or issuers[other] != issuers[name]
                    or leg["asset_id"] != account["assets"][name] or proof["omitted"][name] != leg["asset_id"]):
                raise _blocked()
        reserved = {issuers[s] for s in held}
        if inherited and len(reserved) != len(held):
            raise _blocked()
        for name in candidates:
            if issuers[name] in reserved or name in proof["omitted"]:
                raise _blocked()
            reserved.add(issuers[name])
        return {s: issuers[s] for s in held.union(candidates)}
    except (KeyError, ValueError, TypeError, AttributeError):
        raise _blocked() from None


def check_positions(proposal, symbol, positions):
    """Use the same fresh broker positions as the final cash and identity checks."""
    issuers = validate(proposal)
    account = proposal["account"]
    if symbol not in issuers or symbol in account["balances"]:
        raise _blocked()
    # All sales settle before buys. Only preceding purchases may already be held.
    expected = set(account["balances"])
    for leg in proposal["legs"]:
        if "shares" in leg and leg.get("retain", "0") == "0":
            expected.discard(leg["symbol"])
    for leg in proposal["legs"]:
        if leg["symbol"] == symbol:
            break
        # A zero in the funded view keeps its issuer reservation but creates no position.
        if "notional" in leg and leg["notional"] != "0":
            expected.add(leg["symbol"])
    seen = set()
    for position in positions:
        other = position.symbol
        if (other in seen or str(position.asset_id) != account["assets"].get(other)
                or other != BILL and (other not in issuers or issuers[other] == issuers[symbol])):
            raise _blocked()
        seen.add(other)
    if seen != expected:
        raise _blocked()
