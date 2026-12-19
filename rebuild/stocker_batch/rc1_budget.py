"""Per-invocation limits for guarded PAPER openings."""

from contextlib import contextmanager
from time import monotonic, sleep

from .alpaca_paper import PaperReadBlocked

LIMIT = 512
READ_INTERVAL = 0.5


@contextmanager
def limited(client):
    from .paper_orders import GuardedClient

    if isinstance(client, GuardedClient) or vars(client).get("opening_budget") is not None:
        raise PaperReadBlocked("RC1_AUTOMATION_HELD")
    client.opening_budget = OpeningBudget()
    try:
        yield
    finally:
        client.opening_budget = None


class OpeningBudget:
    def __init__(self):
        self.calls = 0
        self.started = monotonic()

    def require_available(self):
        if self.calls >= LIMIT:
            raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")

    def charge(self):
        self.require_available()
        self.calls += 1
        return monotonic()

    def pace(self, started):
        wait = READ_INTERVAL - (monotonic() - started)
        if wait > 0:
            sleep(wait)

    def check(self, plan, deadline, *, completed=0):
        sales, buys = len(plan.exits), len(plan.buys)
        if type(completed) is not int or not 0 <= completed <= sales + buys:
            raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")
        if not sales and not buys:
            return
        now = monotonic()
        # Only the confirmed prefix can reuse local receipts. Sales precede buys.
        remaining = 8 * max(0, sales - completed) + 7 * (buys - max(0, completed - sales)) + 6
        mean = max(READ_INTERVAL, (now - self.started) / max(self.calls, 1))
        if self.calls + remaining > LIMIT or now + mean * remaining + 10 >= deadline:
            raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")
