"""Per-invocation limits for the automatic PAPER worker."""

from time import monotonic, sleep

from .alpaca_paper import PaperReadBlocked

LIMIT = 512
READ_INTERVAL = 0.5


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

    def check(self, plan, deadline):
        if not plan.exits and not plan.buys:
            return
        now = monotonic()
        remaining = 8 * len(plan.exits) + 7 * len(plan.buys) + 6
        mean = max(READ_INTERVAL, (now - self.started) / max(self.calls, 1))
        if self.calls + remaining > LIMIT or now + mean * remaining + 10 >= deadline:
            raise PaperReadBlocked("RC1_OPENING_BUDGET_EXHAUSTED")
