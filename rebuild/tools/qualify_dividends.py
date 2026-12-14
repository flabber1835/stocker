"""Observe published cash dividend candidates without authorizing a trading decision."""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
from uuid import UUID

from stocker_batch.alpaca_data import DATA_ORIGIN, MarketData, symbol_batches
from stocker_batch.alpaca_paper import parse_nonzero_uuid
from stocker_batch.paper_orders import valid_paper_symbol
from stocker_batch.planning import PlanningRefused, session_input


MAX_PAGES = 32


class DividendProbe(MarketData):
    def observe(self, first: date, last: date, symbols: set[str]) -> dict:
        if first > last or not symbols or not all(map(valid_paper_symbol, symbols)):
            raise ValueError("Supply an ordered date range and literal Alpaca symbols")
        start, end = first - timedelta(days=7), last + timedelta(days=90)
        candidates = []
        outside = []
        seen: set[UUID] = set()
        for batch in symbol_batches(symbols):
            params = {
                "symbols": ",".join(batch), "types": "cash_dividend", "data_quality": "all",
                "start": start.isoformat(), "end": end.isoformat(), "limit": 1000,
            }
            tokens = set()
            for _ in range(MAX_PAGES):
                page = self._get_json(DATA_ORIGIN, "/v1/corporate-actions", params)
                groups = page.get("corporate_actions") if isinstance(page, dict) else None
                if not isinstance(groups, dict) or set(groups) - {"cash_dividends"} or "next_page_token" not in page:
                    raise ValueError("Invalid Alpaca dividend page")
                rows = groups.get("cash_dividends", [])
                if not isinstance(rows, list):
                    raise ValueError("Invalid dividend records")
                for row in rows:
                    if not isinstance(row, dict) or row.get("symbol") not in batch:
                        raise ValueError("Unexpected dividend symbol")
                    identifier = parse_nonzero_uuid(row.get("id"))
                    if identifier is None or identifier in seen:
                        raise ValueError("Missing or repeated dividend ID")
                    seen.add(identifier)
                    ex = session_input(row.get("ex_date"))
                    processed = session_input(row.get("process_date"))
                    if not start <= processed <= end:
                        raise ValueError("Unexpected processing date")
                    if first <= ex <= last:
                        candidates.append(row)
                        if not first <= processed <= last:
                            outside.append(row["id"])
                token = page["next_page_token"]
                if token in (None, ""):
                    break
                if not isinstance(token, str) or not token.strip() or token in tokens or not rows:
                    raise ValueError("Invalid dividend page continuation")
                tokens.add(token)
                params = {**params, "page_token": token}
            else:
                raise ValueError("Dividend probe page limit exceeded")
        return {
            "observed_at": datetime.now(timezone.utc).isoformat(), "symbols": sorted(symbols),
            "ex_dates": [first.isoformat(), last.isoformat()],
            "process_dates": [start.isoformat(), end.isoformat()],
            "candidates": candidates, "outside_original_window": outside,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=session_input)
    parser.add_argument("last", type=session_input)
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    try:
        result = DividendProbe().observe(args.first, args.last, set(args.symbols))
    except (PlanningRefused, ValueError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, default=str, allow_nan=False))


if __name__ == "__main__":
    main()
