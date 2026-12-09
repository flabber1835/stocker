"""Timing for the durable execution-authority display verdict."""
from datetime import timedelta


FRESHNESS = timedelta(minutes=5)
IDLE_OBSERVER_SECONDS = 25
FENCE_AND_PUBLICATION_SECONDS = 10


def renewal_age(scheduler_poll_seconds: int) -> timedelta:
    """Start while there is still time to observe and publish under a live fence."""
    lead = IDLE_OBSERVER_SECONDS + scheduler_poll_seconds + FENCE_AND_PUBLICATION_SECONDS
    return timedelta(seconds=max(0, int(FRESHNESS.total_seconds()) - lead))
