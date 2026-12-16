from decimal import Decimal as D
from unittest.mock import Mock

import pytest

from stocker_batch import rc1_actions, rc1_prices
from stocker_batch.planning import PlanningRefused
from test_rc1_formation import CASH, DAYS, form, panel
from test_v3_feed import CASH as ROW, DAY


@pytest.mark.parametrize("kind", ["forward_splits", "reverse_splits", "cash_dividends"])
@pytest.mark.parametrize("ex", [None, "malformed", "2026-01-02"])
def test_action_date_cannot_disappear(tmp_path, kind, ex):
    row = dict(ROW, effective_date=str(DAY), ex_date=ex)
    if not ex:
        del row["ex_date"]
    source = Mock()
    source._get_json.side_effect = [dict(corporate_actions={kind: [row]}, next_page_token=None),
                                    dict(corporate_actions={}, next_page_token=None)]
    with pytest.raises(PlanningRefused):
        rc1_actions.capture(tmp_path, source, DAY, DAY)
    assert not list(tmp_path.glob("*.gz"))


def test_conflicting_signal_open_blocks_actual_formation():
    data = panel()
    for stock in data.stocks.values():
        stock.opens[DAYS[300]] = (D(100), D(50))
    with pytest.raises(PlanningRefused, match="opening"):
        form.replay(data, CASH)


def test_daily_factor_allows_rounding_but_rejects_wrong_domain():
    def parse(opening):
        raw = {DAY: dict(o=D(100), c=D(120), v=D(1))}
        split = {DAY: dict(o=D(opening), c=D(60), v=D(1))}
        return rc1_prices._quotes("ABC", (DAY,), raw, split)
    assert parse("50.04").raw_open == 100
    with pytest.raises(PlanningRefused):
        parse("100")


def test_frozen_chunk_rechecks_opening_prices(tmp_path):
    import gzip
    from hashlib import sha256

    source = {DAY: dict(o=D(100), c=D(120), v=D(1))}
    valid = rc1_prices._quotes("ABC", (DAY,), source, source)
    payload = rc1_prices.Chunk(equities={"ABC": valid.model_copy(update={"signal_open": D(50)})})
    scope = f"rc1-sip-1|{[DAY]}|ABC".encode()
    data = gzip.compress(payload.model_dump_json().encode())
    (tmp_path / (sha256(scope).hexdigest() + ".gz")).write_bytes(sha256(scope + data).digest() + data)
    with pytest.raises(PlanningRefused):
        rc1_prices._chunk(tmp_path, None, ["ABC"], [DAY], None)
