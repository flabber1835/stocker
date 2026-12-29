"""Keep a stable strategy security across corroborated listing changes only."""

from collections import defaultdict
from decimal import Decimal

from . import rc1_action_index, rc1_evidence, rc1_history
from .aegis_books import require


def _change(day, kind, row):
    event = rc1_action_index._event(kind, row)
    require((event.session or event.process_date) == day)
    fields = {"id", "process_date", "old_cusip", "new_cusip", "new_symbol", "effective_date", "ex_date"}
    if kind == "name_changes":
        # Processing alone cannot establish a rename. Also require today's observed change of listing.
        require(row.keys() <= fields | {"old_symbol"} and event.process_date == day
                and (row["old_symbol"] != row["new_symbol"] or row["old_cusip"] != row["new_cusip"])
                and row.get("ex_date") in (None, str(day)))
        return Decimal(1)
    require(row.keys() <= fields | {"symbol", "record_date", "payable_date", "old_rate", "new_rate"}
            and row.get("ex_date") == str(day) and row.get("new_symbol", row["symbol"]) == row["symbol"]
            and row["old_cusip"] != row["new_cusip"])
    ratio = rc1_history.split_ratio(row)
    require(ratio and 0 < ratio < 1)
    return ratio


def _replacement(snapshot, obs, eligible, old, key, dest, item, row, cusips, reference):
    """The new CUSIP must resolve independently to the dated catalog entry."""
    code = row.get("new_cusip")
    figi = [item.decision.composite, item.decision.share_class]
    require(all(figi) and all(old["figi"]) and item.decision.status == "eligible"
            and rc1_evidence.valid_cusip(code) and cusips.get(dest) == code
            and rc1_evidence.valid_cusip(row.get("old_cusip")) and old.get("cusip") == row["old_cusip"]
            and not old["issuer"].startswith("UNRESOLVED:") and old["raw"] and old["raw"] > 0)
    updated = dict(old, ticker=item.asset.ticker, figi=figi, cusip=code)
    new_security = "old_symbol" in row and code != old["cusip"]
    if key != dest or figi != old["figi"] or new_security:
        require(key == dest or (key not in eligible and dest not in snapshot["assets"]
                                and dest not in snapshot.get("identities", {})))
        require(reference and old["issuer"].startswith("SEC_CIK:")
                and (key == dest or figi == old["figi"]))
        issuer = reference.resolve(item.asset, item.decision, obs.receipt.captured_at)
        require(issuer == "SEC_CIK:" + old["issuer"].removeprefix("SEC_CIK:").zfill(10))
        updated["issuer_evidence"] = reference.digest
    return updated


def prepare(snapshot, obs, eligible, required, cusips, reference):
    """Project a copy for this transition. Do not rewrite the previous state or vendor action."""
    before, current = defaultdict(list), defaultdict(list)
    for key, asset in snapshot["assets"].items():
        before[asset["ticker"]].append(key)
    for key, entry in eligible.items():
        current[entry.asset.ticker].append(key)
    assets = snapshot["assets"].copy()
    watches = snapshot.get("announcements", {}).copy()
    changes = {}
    day = obs.receipt.session
    for kind in ("name_changes", "reverse_splits"):
        for row in obs.actions.groups.get(kind, ()):
            when = row.get("ex_date") or row.get("effective_date") or row["process_date"]
            name = row.get("old_symbol") if kind == "name_changes" else row.get("symbol")
            target = row.get("new_symbol", name)
            if (when != str(day) or name not in before or target not in current
                    or kind == "reverse_splits" and row.get("new_cusip") in (None, row.get("old_cusip"))):
                continue
            key, = before[name]
            dest, = current[target]
            old = snapshot["assets"][key]
            if old["sid"] not in required and dest not in cusips:
                continue
            require(dest not in changes and key in assets and (name == target or name not in current))
            updated = _replacement(snapshot, obs, eligible, old, key, dest, eligible[dest], row, cusips, reference)
            ratio = _change(day, kind, row)
            del assets[key]
            assets[dest] = updated
            if key != dest and key in watches:
                require(dest not in watches)
                watches[dest] = watches.pop(key)
            changes[dest] = (name, target, kind, row, ratio)
    if not changes:
        return snapshot, changes
    return dict(snapshot, assets=assets, announcements=watches), changes


def check(changes, index):
    for name, target, kind, row, _ in changes.values():
        require(index.get(name) == index.get(target) == [(kind, row)])
