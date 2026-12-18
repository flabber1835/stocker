from dataclasses import replace
import gzip
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import figi, figi_cache, rc1_collect as collect, rc1_formation as form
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
    monkeypatch.setattr(inputs, "evidence", lambda *_: {"A": DAYS[0], "C": DAYS[0]})
    monkeypatch.setattr(form, "_distributions", lambda *_: {})
    monkeypatch.setattr(inputs, "benchmarks", lambda *_: {"SPY": {}, "BIL": {DAY: 99}})
    monkeypatch.setattr(inputs.Bars, "historical_rows", lambda self, names, *_: {name: {} for name in names})
    monkeypatch.setattr(inputs, "freeze", lambda *_: None)
    monkeypatch.setattr(form.dividends, "capture", lambda *args, **kwargs: {})
    monkeypatch.setattr(form.leaders, "capture", lambda *_: {})
    data = form.panel(tmp_path, DAY, rows)
    assert data.classifications == {rows[0].asset_id: YES, rows[2].asset_id: ADR}
    assert data.stocks.keys() == set(map(str, data.classifications))
    assert mapper.lookup.call_count == 1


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
    assert handover.publish(*args) == first
    assert collect.latest(database) == row
    catalog, saved = collect.restore(database, row)
    assert catalog is None and not figi_cache.read(database, DAY)
    assert saved.formation_types == ({} if legacy else types)
    if not legacy:
        panel.classifications[next(iter(types))] = ADR
        with pytest.raises(PlanningRefused) as blocked:
            handover.publish(*args)
        assert blocked.value.reason == "RC1_HANDOVER_CONFLICT"
        assert collect.latest(database) == row
