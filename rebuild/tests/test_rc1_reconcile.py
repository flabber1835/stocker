from decimal import Decimal as D

import pytest

from stocker_batch import rc1_reconcile
from stocker_batch.alpaca_paper import PaperReadBlocked


def test_sell_cash_requires_exact_reduction_and_remaining_balance():
    holding = {"AB": D("16")}
    leg = dict(symbol="AB", starting_shares="16", shares="7.2", retain="8.8", asset_id="original")
    receipt = dict(shares="7.2", retained_shares="8.8", remaining_shares="8.8", asset_id="original",
                   fill_price="40", filled_shares="7.2")
    trade = dict(side="sell", symbol="AB", qty="7.2", price="40")
    for patch in (dict(remaining_shares="0"), dict(filled_shares="7.1"), dict(asset_id="changed")):
        with pytest.raises(PaperReadBlocked):
            rc1_reconcile._match(leg, receipt | patch, [trade], holding)
    assert rc1_reconcile._match(leg, receipt, [trade], holding) == D("288")
    assert holding == {"AB": D("8.8")}
    with pytest.raises(PaperReadBlocked):
        rc1_reconcile._match(leg, receipt, [trade], holding)
