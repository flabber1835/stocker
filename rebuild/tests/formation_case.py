"""A cash-only formation case shared with the legacy witness capture."""

from datetime import date

from stocker_batch.paper_bootstrap import PaperBootstrap
from stocker_batch.planning import closing_calendar


def formation_case(session=date(2026, 12, 7)):
    axis = closing_calendar(session).sessions_window(session.isoformat(), -127).strftime("%Y-%m-%d").tolist()
    bars = [{"session": day, "raw_close": str(100 + index // 3 + index % 2),
             "signal_close": 100 + index // 3 + index % 2, "volume": 1_000_000}
            for index, day in enumerate(axis)]
    listings = {}
    for index in range(25):
        name = f"S{index:02d}"
        listings[name] = {"ticker": name, "issuer_id": "ISSUER-00" if index == 1 else f"ISSUER-{index:02d}",
                          "category": "Domestic Common Stock", "first_session": axis[0], "bars": bars}
    return PaperBootstrap.model_validate({
        "schema": "stocker.paper-bootstrap/1",
        "portfolio_initialized": False,
        "prior": {"session": axis[-2], "cash": "125000", "peak_nav": "125000", "receivables": "0",
                  "controller_mode": "full-risk-no-episode", "pending_intents": [], "positions": {}},
        "window": {"schema": "stocker.paper-price-window/1", "session": session.isoformat(), "securities": listings,
                   "seed": {"formation_started": False, "orders": [
                       {"session": day, "order": []} for day in axis[-5:-1]
                   ]}},
    })
