"""Optional all-stock sensitivity analysis. Never change the primary study."""

from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256

from stocker_batch import postgres, rc1_formation
from stocker_batch.planning import PlanningRefused


ACTION_REFUSALS = frozenset({
    "RC1_FOREIGN_DIVIDEND_UNPROVEN", "RC1_FORMATION_ACTION_UNRESOLVED", "RC1_ACTION_UNRESOLVED",
})


def action_sample(panel, digest):
    """Pre-screen the full observation interval without consuming either engine's decisions."""
    openings = set(panel.days[300:])
    rejected = defaultdict(set)
    for key, stock in panel.stocks.items():
        for event in panel.boundaries.get(stock.asset.ticker, ()):
            if event.session in openings and event.ratio is None:
                rejected[key].add("NON_SPLIT_BOUNDARY")
    for day, key in sorted(panel.events):
        if day not in openings or key not in panel.stocks:
            raise ValueError("Out-of-study event")
        try:
            rc1_formation._actions(panel, day, key)
        except PlanningRefused as exc:
            if exc.reason not in ACTION_REFUSALS:
                raise
            rejected[key].add(exc.reason)
    retained = {key: stock for key, stock in panel.stocks.items() if key not in rejected}
    if not retained:
        raise ValueError("No stocks with complete action coverage")
    manifest = dict(study="action-sample-v1", parent=digest, admitted=sorted(retained),
                    excluded={k: sorted(v) for k, v in rejected.items()})
    derived = sha256(postgres.canonical_json(manifest)).hexdigest()
    counts = Counter(reason for reasons in rejected.values() for reason in reasons)
    return replace(panel, stocks=retained), derived, dict(
        parent=digest, stocks=len(retained), excluded=len(rejected), reasons=dict(counts))
