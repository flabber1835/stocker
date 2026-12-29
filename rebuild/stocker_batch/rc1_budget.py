"""Per-invocation limits for guarded PAPER openings."""

from contextlib import contextmanager
from time import monotonic, sleep

from .alpaca_paper import PaperReadBlocked

LIMIT = 512
READ_INTERVAL = 0.5
OBSERVATION_READS = 6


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
        self.history_reads = 0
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

    def check(self, plan, deadline, *, completed=0, reserve_confirmation=False, fractional=False, funded_buys=None,
              posting=False):
        sales, buys = len(plan.exits), len(plan.buys)
        quiet = not sales and not buys
        if funded_buys is not None:
            if fractional or type(funded_buys) is not int or not 0 <= funded_buys <= buys:
                raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")
            buys = funded_buys
        minimum = sales if funded_buys is not None else 0
        if type(completed) is not int or not minimum <= completed <= sales + buys:
            raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")
        if quiet:
            return
        now = monotonic()
        # Only the confirmed prefix can reuse local receipts. Sales precede buys.
        exits = max(0, sales - completed)
        entries = buys - max(0, completed - sales)
        remaining = 8 * exits + 7 * entries + OBSERVATION_READS
        if posting:
            remaining += exits + entries
        if fractional or funded_buys is not None:
            remaining += entries * OBSERVATION_READS
        if fractional:
            remaining += 2  # Session clock and buying power before the first group receipt.
        waits = entries if fractional or funded_buys is not None else 0
        if reserve_confirmation:
            # One acknowledged lookup per remaining order, plus sales position evidence.
            waits = exits + entries
            remaining += exits
        remaining += 2 * waits
        self._reserve(now, deadline, remaining, waits)

    def before_fractional_buy(self, deadline, *, posting=False):
        # One submission and one lookup pair, then a possible cent check and final observation.
        self._reserve(monotonic(), deadline, 3 + int(posting) + 2 * OBSERVATION_READS, 1)

    def before_max_sale(self, deadline):
        # Submission, one lookup pair, remaining shares, posted funds and final observation.
        self._reserve(monotonic(), deadline, 5 + OBSERVATION_READS, 1)

    def _reserve(self, now, deadline, remaining, waits):
        from .paper_orders import PENDING_NEW_WAITS

        remaining += self.history_reads
        mean = max(READ_INTERVAL, (now - self.started) / max(self.calls, 1))
        if self.calls + remaining > LIMIT or now + mean * remaining + waits * PENDING_NEW_WAITS[0] + 10 >= deadline:
            raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")
