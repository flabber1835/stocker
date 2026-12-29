"""An adopted reconstruction can seed a shadow without creating any financial authority."""

from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json

import pytest

from stocker_batch import rc1_panel, testudo, testudo_batch, testudo_collection, testudo_epoch
from stocker_batch.planning import closing_calendar
from stocker_batch.postgres import canonical_json
import test_rc1_formation as formation
from test_testudo_cycle import mature, snapshot, tape


@pytest.fixture
def evidence(mature, monkeypatch):
    frame = mature[-1]
    state = snapshot(frame)
    day = state.signals.session
    cal = closing_calendar(day)
    axis = tuple(cal.sessions_window(day, -300).date)
    monkeypatch.setattr(formation, "DAYS", tuple(cal.sessions_window(testudo.ORIGIN, -300).date)
                        + tuple(cal.sessions_window(testudo.ORIGIN, 129).date)[1:])
    links, rows = {}, {}
    data = formation.panel()
    for sid, item in data.stocks.items():
        key = item.asset.asset_id
        rows[key] = rc1_panel.Series(item.asset, axis[0], day, item.bars[-300:])
        links[key] = testudo_collection.Link(asset=item.asset, security_id=sid, issuer_id="SID:" + sid,
                                             previous_signal=item.bars[-1].raw_close)
    # Give the disclosed 30 vs 29 comparison a genuine nonleader eligibility difference.
    last = max(rows)
    bars = rows[last].bars
    rows[last] = replace(rows[last], bars=(*bars[:-1], bars[-1].model_copy(update={"volume": 0.0})))
    history = rc1_panel.History(None, rows, {d: data.spy[d] for d in axis})
    checkpoint = state.model_dump_json().encode()
    held = len(state.portfolio.book.holdings)
    target = str(state.decision.target)
    base = dict(schema="testudo-research-baseline/1", scope="offline research", authorizes_trading=False,
                certified_for_trading=False, broker_state_imported=False,
                history=dict(provider_history_verified=False, classification="reconstructed", originals_unchanged=True,
                             archive_eligibility_through=str(axis[-3]), reconstruction_start=str(axis[-2]),
                             scenario="prior_wide"),
                strategy=dict(profile="testudo/1", origin="2016-01-04", initial_usd="50000", rebalance_drift="0.075",
                              controller="original Sentinel", shared_stops="selective volatility-adjusted"),
                checks=dict(sessions=state.decision.checkpoint.closes, reconstructed_signals=2,
                            target_differences_vs_adopted_scenario=0),
                result=dict(close=str(day), stock_positions=held, next_stock_target=target))
    review = dict(expected_sha256=sha256(checkpoint).hexdigest(), trading=False, orders=0, epoch="2016-01-04",
                  session=str(day), next=str(state.decision.next_open), held=held, decision=target,
                  equal_cash=True, equal_positions=True, equal_nav=True, equal_decision=True, same_leaders=True,
                  history_matches=True, original_ranking=30, new_ranking=29)
    return base, review, checkpoint, tape(frame), history, links


def qualify(evidence, **overrides):
    base, review, checkpoint, market, history, links = evidence
    baseline = canonical_json(base)
    adopted = sha256(baseline).hexdigest()
    comparison = canonical_json(dict(review, baseline=adopted, history_sha256=testudo_batch.history_digest(history),
                                     links_sha256=testudo_collection.link_digest(links)))
    args = dict(adopted=adopted, compared=sha256(comparison).hexdigest(), market_pin=sha256(market).hexdigest())
    return testudo_epoch.qualify(baseline, comparison, checkpoint, market, history, links, **(args | overrides))


def test_retired_2016_receipt_cannot_seed_a_new_candidate(evidence, monkeypatch):
    # Exercise the exact receipt check with fully matching synthetic evidence.
    assert testudo_epoch._RETIRED_2016_RECEIPT == "89c32e17d0ad3f9599a523e2f20625ad25e6e106580d1fa6b7365fdd55d95b0d"
    synthetic = sha256(canonical_json(evidence[0])).hexdigest()
    monkeypatch.setattr(testudo_epoch, "_RETIRED_2016_RECEIPT", synthetic)
    with pytest.raises(ValueError, match="retired.*SEC filing dates"):
        qualify(evidence)


def test_candidate_retains_discrepancy_and_rejects_replacement_pins(evidence):
    result = json.loads(qualify(evidence))
    assert result["trading_authorized"] is False and result["original_ranking"] != result["retained_ranking"]
    for name in ("adopted", "compared", "market_pin"):
        with pytest.raises(ValueError):
            qualify(evidence, **{name: "0"*64})


@pytest.mark.parametrize("fault", ["capital", "claims", "leadership", "market", "dates", "authority", "history",
                                    "swap", "spy", "window", "band", "identity", "issuer", "ranking_count",
                                    "leader_order", "recent_basket", "owned_window"])
def test_even_repinned_inconsistent_evidence_fails(evidence, fault, monkeypatch):
    base, review, _, _, history, links = evidence
    if fault == "capital":
        base["strategy"]["initial_usd"] = "125000"
    elif fault == "claims":
        base["history"]["provider_history_verified"] = True
    elif fault == "leadership":
        review["same_leaders"] = False
    elif fault == "ranking_count":
        review["new_ranking"] += 1
    elif fault in ("leader_order", "recent_basket", "owned_window"):
        key = sorted(history.series)[-2] if fault != "owned_window" else min(history.series)
        row = history.series[key]
        bars = list(row.bars)
        index = -200 if fault == "owned_window" else -22
        price = 1 if fault == "recent_basket" else 999
        bars[index] = bars[index].model_copy(update={"raw_close": Decimal(price), "signal_close": float(price)})
        history.series[key] = replace(row, bars=tuple(bars))
    elif fault == "market":
        for k, v in links.items():
            links[k] = v.model_copy(update={"previous_signal": Decimal(1)})
    elif fault == "dates":
        base["checks"]["reconstructed_signals"] = 1
    elif fault == "swap":
        key, row = next(iter(history.series.items()))
        history.series[key] = replace(row, bars=(row.bars[1], row.bars[0], *row.bars[2:]))
    elif fault == "spy":
        history.spy[min(history.spy)] = -1.
    elif fault == "identity":
        key, other = list(history.series)[:2]
        history.series[key] = replace(history.series[key], permanent_id=other)
    elif fault == "issuer":
        for k, v in links.items():
            links[k] = v.model_copy(update={"issuer_id": "mismatch"})
    elif fault == "window":
        data = json.loads(evidence[3])
        data["window"]["dates"].reverse()
        evidence = (*evidence[:3], canonical_json(data), *evidence[4:])
    elif fault == "band":
        monkeypatch.setattr(testudo_epoch.testudo_band, "propose", lambda *args: object())
    elif fault == "history":
        for k, row in history.series.items():
            history.series[k] = replace(row, bars=(*row.bars[:-1], None))
    else:
        review["trading"] = True
    with pytest.raises(ValueError):
        qualify(evidence)
