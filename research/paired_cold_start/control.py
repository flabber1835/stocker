"""Distinguish controller logic from differences in independently formed books."""

from datetime import date
from decimal import Decimal

from stocker_batch import sentinel_replay
from stocker_batch.planning import closing_calendar


def compare_controller(rows):
    """Replay the exact legacy observations independently of either shadow book."""
    prior = None
    changes = []
    comparisons = 0
    for pair in rows:
        day = date.fromisoformat(pair["session"])
        reference = pair["legacy"]
        source = dict(reference["details"]["observation"])
        if source.pop("session") != str(day) or reference["session"] != str(day):
            raise ValueError("Wrong observation date")
        delta = source.pop("damaged_breadth_delta5")
        if prior and len(prior.damage_history) == 5:
            if delta != source["damaged_breadth"] - prior.damage_history[0]:
                raise ValueError("Inconsistent five-session damage history")
        elif delta is not None:
            raise ValueError("Premature damage history")
        observation = sentinel_replay.Observation(session=day, **source)
        decision = sentinel_replay.advance(closing_calendar(day), prior, observation)
        prior = decision.checkpoint
        recorded = reference["details"]["controller"]
        flags = dict(divergence=prior.divergence, owned=prior.owned_cap)
        mismatches = [key for key in flags if recorded[key] != flags[key]]
        if Decimal(reference["exposure"]) != decision.target:
            mismatches.append("exposure")
        if mismatches:
            changes.append(dict(session=str(day), differences=mismatches, target=str(decision.target),
                                recorded=reference["exposure"]))
        comparisons += 1
    if not comparisons:
        raise ValueError("Missing legacy observations")
    return dict(sessions=comparisons, changes=changes)
