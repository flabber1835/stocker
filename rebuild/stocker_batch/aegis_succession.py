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


def check(terms, sid, ticker, historical, current):
    records = json.loads(Path(__file__).with_name("aegis_successions.json").read_bytes(),
                         object_pairs_hook=unique_keys)
    matches = [r for r in records if r["historical"] == historical or r["security_id"] == sid]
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
    _verify(date.fromisoformat(row["effective"]) <= first and re.fullmatch(
        "[0-9]{10}-[0-9]{2}-[0-9]{6}", row["filing"]))
    _verify(row["historical"] == historical and row["security_id"] == sid and current == row["current"]
            and row["ticker"] == listing["ticker"] == ticker and row["asset_id"] == listing["asset_id"]
            and row["exchange"] == listing["exchange"] and row["composite"] == decision["composite"]
            and row["share_class"] == decision["share_class"])
    return {k: row[k] for k in ("ticker", "historical", "current", "effective", "filing")}
