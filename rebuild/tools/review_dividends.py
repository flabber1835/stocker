"""Join the exact directory used in the sealed study to its historical market panel."""

from dataclasses import replace

from stocker_batch import rc1_cold_start as cold, rc1_formation_inputs as inputs
from stocker_batch.rc1_event_history import Evidence, require, _invalid

__all__ = ["Evidence", "classified", "require"]


def classified(root, panel, seal):
    """The paired reader omits the classifications retained in the original capture."""
    if cold._receipt(root) != seal:
        raise _invalid()
    universe = inputs.directory(root, panel.days[-1], None, resume=True)
    found = {}
    for _, group in inputs._classified_batches(root, universe):
        for asset, decision in group.values():
            stock = panel.stocks.get(str(asset.asset_id))
            if stock is None:
                continue
            if asset != stock.asset or asset.asset_id in found:
                raise _invalid()
            found[asset.asset_id] = decision
    if len(found) != len(panel.stocks) or panel.classifications and panel.classifications != found:
        raise _invalid()
    return replace(panel, classifications=found)
