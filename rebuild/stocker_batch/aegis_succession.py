"""Dated issuer lineage from reviewed evidence plus mandatory current admission."""

from datetime import date
import json
from pathlib import Path
import re

from .alpaca_paper import PaperReadBlocked
from .json_fields import unique_keys


def _verify(condition):
    if not condition:
        raise PaperReadBlocked("AEGIS_PAPER_HELD")


def _lineage(sid, historical):
    records = json.loads(Path(__file__).with_name("aegis_successions.json").read_bytes(),
                         object_pairs_hook=unique_keys)
    return [r for r in records if r["historical"] == historical or r["security_id"] == sid]


def _proven(row, sid, ticker, historical, current, listing, decision, opening):
    first = date.fromisoformat(row["verified_open"])
    return (date.fromisoformat(row["effective"]) <= first <= opening
            and re.fullmatch("[0-9]{10}-[0-9]{2}-[0-9]{6}", row["filing"])
            and row["historical"] == historical and row["security_id"] == sid and current == row["current"]
            and row["ticker"] == listing["ticker"] == ticker and row["asset_id"] == listing["asset_id"]
            and row["exchange"] == listing["exchange"] and row["composite"] == decision["composite"]
            and row["share_class"] == decision["share_class"])


def confirmed(row, item, current, opening):
    """Verify historical economic identity without granting an opening authorization."""
    matches = _lineage(row["sid"], row["issuer"])
    return len(matches) == 1 and _proven(
        matches[0], row["sid"], row["ticker"], row["issuer"], current,
        item.asset.model_dump(mode="json"), item.decision.model_dump(mode="json"), opening)


def check(terms, sid, ticker, historical, current):
    matches = _lineage(sid, historical)
    if not matches:
        _verify(current == "SEC_CIK:" + historical.removeprefix("SEC_CIK:").zfill(10))
        return None
    _verify(len(matches) == 1)
    row, = matches
    first = date.fromisoformat(row["verified_open"])
    day = date.fromisoformat(terms["session"])
    _verify(day == first or (day > first and terms.get("aegis_paper") == "continuation/1"
                            and re.fullmatch("[0-9a-f]{64}", terms.get("aegis_series", ""))))
    binding = terms["issuer_admission"]["bindings"][ticker]
    listing, decision = binding["asset"], binding["decision"]
    _verify(_proven(row, sid, ticker, historical, current, listing, decision, day))
    return {k: row[k] for k in ("ticker", "historical", "current", "effective", "filing")}
