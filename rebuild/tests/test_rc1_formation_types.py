from dataclasses import replace
from decimal import Decimal
import gzip
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import figi, figi_cache, rc1_collect as collect, rc1_formation as form, rc1_exit_marks as exits
from stocker_batch import rc1_formation_inputs as inputs, rc1_handover as handover
from stocker_batch.planning import PlanningRefused
from test_figi import asset
from test_figi_cache import NO, YES
from test_rc1_cold_start import environment
from test_rc1_formation import CASH, DAYS
from test_rc1_handover import DAY, SIM, database, prepare


ADR = YES.model_copy(update=dict(kind="ADR", broad="Depositary Receipt"))


def test_sealed_equity_decisions_follow_only_verified_stocks(tmp_path, monkeypatch):
    rows = figi.inventory([asset("A"), asset("B", 2), asset("C", 3), asset("D", 4)])
    (tmp_path / "classifications").mkdir()
    monkeypatch.setattr(inputs, "publish_bytes", lambda path, data: path.write_bytes(data))
    mapper = Mock()
    mapper.lookup.return_value = (YES, NO, ADR, YES)
    inputs.classify(tmp_path, rows, mapper)
    monkeypatch.setattr(inputs, "axis", lambda *_: (DAYS, None))
    monkeypatch.setattr(form.rc1_actions, "capture", lambda *_: Mock(groups={}))
    conflicts = set()
    monkeypatch.setattr(inputs, "evidence", lambda *_: ({"A": DAYS[0], "C": DAYS[0]}, conflicts))
    monkeypatch.setattr(form, "_distributions", lambda *_: {})
    monkeypatch.setattr(inputs, "benchmarks", lambda *_: {"SPY": {}, "BIL": {DAY: 99}})
    monkeypatch.setattr(inputs.Bars, "historical_rows", lambda self, names, *_: {
        name: {DAY: {"c": Decimal(50), "o": Decimal(51), "v": Decimal(100)}} for name in names})
    monkeypatch.setattr(inputs, "freeze", lambda *_: None)
    monkeypatch.setattr(form.dividends, "capture", lambda *args, **kwargs: {})
    monkeypatch.setattr(form.leaders, "capture", lambda *_: {})
    data = form.panel(tmp_path, DAY, rows)
    assert data.classifications == {rows[0].asset_id: YES, rows[2].asset_id: ADR}
    assert data.stocks.keys() == set(map(str, data.classifications))
    assert set(data.exit_marks) == {rows[3].asset_id}
    conflicts.add("D")
    assert not form.panel(tmp_path, DAY, rows).exit_marks
    assert mapper.lookup.call_count == 1


def test_exit_close_requires_current_clean_price_basis_and_positive_volume():
    stock, = figi.inventory([asset("OLD")])
    bars = tuple(form.Observation(session=str(day), raw_close="10", signal_close=10., volume=20.)
                 for day in DAYS[-2:])
    mark = exits.screened(stock, YES, DAYS, bars, {})
    assert mark.bar == bars[-1]
    assert not exits.screened(stock, NO, DAYS, bars, {})
    for last in (None, bars[0], bars[-1].model_copy(update={"volume": 0.}),
                 bars[-1].model_copy(update={"signal_close": 5.})):
        assert not exits.screened(stock, YES, DAYS, (bars[0], last), {})
    assert not exits.screened(stock, YES, DAYS, bars, {"OLD": (form.rc1_history.Boundary(DAY),)})
    duplicate = (form.rc1_history.Boundary(DAY, ratio=2.),) * 2
    assert not exits.screened(stock, YES, DAYS, bars, {"OLD": duplicate})
    sibling, = figi.inventory([asset("OLD", 2)])
    for key, known, day in ((SIM, {}, DAY), (stock.asset_id, {}, DAYS[-2]),
                            (stock.asset_id, {sibling.asset_id: collect.Series(sibling, DAY, DAY, ())}, DAY)):
        with pytest.raises(ValueError, match="exit mark"):
            exits.validate({key: mark}, known, day)


def test_panel_types_are_optional_only_as_a_set_and_never_replace_dated_inventory(monkeypatch):
    a, b = figi.inventory([asset("A"), asset("B", 2)])
    series = {x.asset_id: collect.Series(x, DAYS[0], DAY, ()) for x in (a, b)}
    values = dict(series=series, spy=dict.fromkeys(DAYS[-300:], 100.), bill="98", opens={})
    original = collect.Rolling(**values)
    origin = collect.FORMATION + "a" * 64
    _, old_bytes = collect.encode(DAY, True, origin, original)
    assert gzip.decompress(old_bytes) == original.model_dump_json(exclude={"formation_types"}).encode()
    types = {a.asset_id: YES, b.asset_id: ADR}
    for invalid in ({a.asset_id: YES}, {a.asset_id: YES, b.asset_id: NO}, types | {SIM: YES}):
        with pytest.raises(ValueError, match="formation classifications"):
            collect.Rolling(**values, formation_types=invalid)
    series[b.asset_id] = replace(series[b.asset_id], asset=a)
    with pytest.raises(ValueError, match="formation classifications"):
        collect.Rolling(**values, formation_types=types)
    series[b.asset_id] = replace(series[b.asset_id], asset=b)
    current = collect.Rolling(**values, formation_types=types)
    digest, payload = collect.encode(DAY, False, "daily", current)
    monkeypatch.setattr(figi_cache, "read", lambda *_: Mock(missing=False))
    with pytest.raises(PlanningRefused) as blocked:
        collect.restore(None, (DAY, False, "daily", digest, payload))
    assert blocked.value.reason == "RC1_COLLECTION_CONFLICT"


@pytest.mark.parametrize("legacy", [False, True])
def test_handover_retries_preserve_exact_panel_and_never_backdate_inventory(
        database, environment, monkeypatch, legacy):
    root, panel, expected = prepare(environment, monkeypatch)
    types = {UUID(key): YES for key in panel.stocks}
    panel.classifications.clear()
    if not legacy:
        panel.classifications.update(types)
    args = database, root, DAY, CASH, SIM, expected
    first = handover.publish(*args)
    row = collect.latest(database)
    panel.classifications.clear()
    panel.classifications.update(reversed(types.items()))
    outside, = figi.inventory([asset("OLD", 999)])
    panel.exit_marks[outside.asset_id] = exits.ExitMark(
        asset=outside, decision=YES, bar=next(iter(panel.stocks.values())).bars[-1])
    assert handover.publish(*args) == first
    assert collect.latest(database) == row
    catalog, saved = collect.restore(database, row)
    assert catalog is None and not figi_cache.read(database, DAY)
    assert saved.formation_types == ({} if legacy else types)
    assert not saved.exit_marks
    if not legacy:
        panel.classifications[next(iter(types))] = ADR
        with pytest.raises(PlanningRefused) as blocked:
            handover.publish(*args)
        assert blocked.value.reason == "RC1_HANDOVER_CONFLICT"
        assert collect.latest(database) == row
