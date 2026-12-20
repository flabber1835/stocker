"""Immutable review observations. No portfolio decisions or settlement."""

from datetime import date, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from . import postgres, rc1_actions, rc1_daily, rc1_evidence, rc1_pending_prices
from .alpaca_data import action_window
from .alpaca_paper import PAPER_ORIGIN
from .planning import Contract, PlanningRefused, Session, V5_SLOTS, closing_calendar
from .ranking import Name
from .rc1_event_terms import Listing
from .v3_allocation import BILL


LIMIT = 2 * 1024 * 1024
FOLDER = "review-evidence"


def _invalid():
    return PlanningRefused("RC1_REVIEW_EVIDENCE_INVALID", "Verify the dated review observations")


def path(root: Path, day: date) -> Path:
    result = root / FOLDER / f"{day}.json"
    if result.resolve() != result:
        raise _invalid()
    return result


def query(symbols, first, last):
    return dict(symbols=",".join(sorted(symbols)), start=str(first), end=str(last), data_quality="all", limit=1000)


class Observation(Contract):
    version: Literal["rc1-review-observation-1"]
    session: Session
    account: UUID
    observed: AwareDatetime
    previous_receipt: rc1_daily.Digest
    receipt: rc1_daily.Digest
    listings: dict[Name, Listing] = Field(min_length=1, max_length=V5_SLOTS + 1)
    assets: dict[str, dict[str, str]]
    actions: str
    prices: dict[Name, rc1_pending_prices.Pair]

    def encode(self):
        payload = self.model_dump(mode="json")
        return postgres.canonical_json(dict(payload=payload, sha256=sha256(postgres.canonical_json(payload)).hexdigest()))

    def check(self):
        day = self.session
        rc1_daily._ready(day, self.observed)
        previous = closing_calendar(day).previous_session(day).date()
        if (not self.account.int or len(self.listings.keys() - {BILL}) > V5_SLOTS
                or self.assets.keys() != {item.cusip for item in self.listings.values()}
                or self.prices.keys() != {item.ticker for item in self.listings.values()}
                or len(self.assets) != len(self.listings) or len(self.prices) != len(self.listings)):
            raise _invalid()
        if len({item.asset_id for item in self.listings.values()}) != len(self.listings):
            raise _invalid()
        for item in self.listings.values():
            asset = self.assets[item.cusip]
            if (item.session != day or not rc1_evidence.valid_cusip(item.cusip)
                    or not rc1_evidence.asset_response(asset)
                    or not item.asset_id.int or asset.get("id") != str(item.asset_id)
                    or asset.get("symbol") != item.ticker or asset.get("cusip", item.cusip) != item.cusip
                    or asset.get("status") != "active" or asset.get("class") != "us_equity"
                    or tuple(p.session for p in self.prices[item.ticker]) != (previous, day)):
                raise _invalid()
        groups = json.loads(self.actions, object_hook=rc1_actions._decode)
        if (not isinstance(groups, dict) or any(not isinstance(rows, list) for rows in groups.values())
                or _encode_actions(groups) != self.actions):
            raise _invalid()
        rc1_actions._validate(groups, *action_window(day, day), set())

    # Only answer the literal calls made by the ordinary reviewer for this exact scope.
    def _get_json(self, origin, endpoint, params):
        code = endpoint.removeprefix("/v2/assets/")
        if origin != PAPER_ORIGIN or params or endpoint != "/v2/assets/" + code or code not in self.assets:
            raise _invalid()
        return self.assets[code]

    def get(self, endpoint, params):
        if endpoint != rc1_actions.PATH or params != query(self.prices, *action_window(self.session, self.session)):
            raise _invalid()
        return dict(corporate_actions=json.loads(self.actions, object_hook=rc1_actions._decode))

    def historical_rows(self, symbols, days, adjustment, close):
        calendar = closing_calendar(self.session)
        if (symbols != self.prices.keys() or adjustment not in ("raw", "dividend")
                or days != [calendar.previous_session(self.session).date(), self.session]
                or close != calendar.session_close(self.session).to_pydatetime()):
            raise _invalid()
        return {ticker: {p.session: (p.raw if adjustment == "raw" else p.adjusted).model_dump() for p in pair}
                for ticker, pair in self.prices.items()}


def _encode_actions(groups):
    return json.dumps(groups, sort_keys=True, allow_nan=False, default=rc1_actions._encode)


def read(root, day):
    try:
        file = path(root, day)
        info = file.lstat()
        if (info.st_mode != stat.S_IFREG | 0o600 or info.st_nlink != 1 or info.st_uid != os.getuid()
                or file.parent.stat().st_uid != os.getuid()
                or file.parent.stat().st_mode != stat.S_IFDIR | 0o700 or not 0 < info.st_size <= LIMIT):
            raise _invalid()
        with file.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise _invalid()
            data = stream.read(LIMIT + 1)
        record = Observation.model_validate(json.loads(data, object_pairs_hook=postgres.unique_keys)["payload"])
        if record.session != day or record.encode() != data:
            raise _invalid()
        record.check()
        return record, sha256(data).hexdigest()
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError):
        raise _invalid() from None


def collect(root, day, account, listings, catalog, previous_receipt, receipt, source, *, start, clock):
    """Use the last published listing identities solely to scope fresh observation."""
    rc1_daily._ready(day, start)
    file = path(root, day)
    calendar = closing_calendar(day)
    days = [calendar.previous_session(day).date(), day]
    close = calendar.session_close(day).to_pydatetime()
    names = {item.ticker for item in listings.values()}
    if (not names or len(names) != len(listings) or len(listings.keys() - {BILL}) > V5_SLOTS
            or catalog.session != day):
        raise _invalid()
    assets = {}
    for item in listings.values():
        code = item.cusip
        entry = catalog.entries.get(item.asset_id)
        if (not entry or item.asset_id != entry.asset.asset_id or item.ticker != entry.asset.ticker
                or not rc1_evidence.valid_cusip(code) or code in assets):
            raise _invalid()
        response = source._get_json(PAPER_ORIGIN, "/v2/assets/" + code, {})
        if not rc1_evidence.matches(response, entry.asset, code):
            raise _invalid()
        assets[code] = {k: response[k] for k in ("id", "symbol", "exchange", "class", "status", "cusip")
                        if k in response}
    groups = source.get(rc1_actions.PATH, query(names, *action_window(day, day))).get("corporate_actions")
    raw = source.historical_rows(names, days, "raw", close)
    adjusted = source.historical_rows(names, days, "dividend", close)
    prices = {name: rc1_pending_prices.capture(name, days, raw, adjusted) for name in names}
    stamp = clock()
    rc1_daily._ready(day, stamp)
    if stamp < start:
        raise _invalid()
    record = Observation(version="rc1-review-observation-1", session=str(day), account=account,
                         observed=stamp.astimezone(timezone.utc), previous_receipt=previous_receipt.hex(),
                         receipt=receipt.hex(), listings=listings, assets=assets, prices=prices,
                         actions=_encode_actions(groups))
    record.check()
    data = record.encode()
    if len(data) > LIMIT:
        raise _invalid()
    try:
        rc1_daily._publish(root, file, data)
    except FileExistsError:
        if read(root, day)[0].encode() != data:
            raise _invalid() from None
