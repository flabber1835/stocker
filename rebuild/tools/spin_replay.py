"""Strict historical control retaining the pre-pending amount checks."""

from stocker_batch import rc1_event_spin
from tools import paired_dividends, review_dividends


def market(panel, end, rows, book, previous, plan, *, histories=None):
    session = panel.days[end]
    for key in sorted({lot.security_id for lot in (*book.holdings, *book.entries)}):
        paired_dividends.distinct(panel, session, key)
        review_dividends.require(panel, session, key, histories)
    return rc1_event_spin.market(panel, end, rows, book, previous, plan)
