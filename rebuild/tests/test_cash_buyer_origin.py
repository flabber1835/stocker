"""A separately selected offline study can measure the first 40 buyer returns."""

from datetime import timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest

import test_cash_buyer_study as sample
from stocker_batch import rc1_actions, rc1_cold_start as cold
from stocker_batch.alpaca_data import action_window
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi_cache import YES
from test_qualify_cash_buyer import SEAL, receipt
from test_rc1_cold_start import offline
from test_rc1_formation import CASH, DAYS, panel
from test_rc1_online import ROWS
from tools import qualify_cash_buyer as buyer


@pytest.mark.parametrize("end", [260, 299, 300])
def test_study_version_and_exact_return_across_first_open(tmp_path, monkeypatch, end):
    offline(monkeypatch)
    monkeypatch.setattr("socket.socket.connect", lambda *_: pytest.fail("network access"))
    final, day = DAYS[-1], DAYS[end]
    close = closing_calendar(final).session_close(final).to_pydatetime()
    monkeypatch.setattr(cold.inputs, "now", lambda: close + timedelta(hours=1))
    deal = dict(sample.DEAL, effective_date=str(day), process_date=str(day))
    # Move the buyer's exceptional 550 close and its event together.
    monkeypatch.setattr(sample, "DAY", day)
    monkeypatch.setattr(sample, "DEAL", deal)
    client, source, mapper = Mock(), Mock(), Mock()
    client.request.return_value = ROWS
    source._get_json.side_effect = sample._page
    mapper.lookup.side_effect = lambda batch: (YES,) * len(batch)
    root, extra = tmp_path / "study", tmp_path / "lookup"
    with monkeypatch.context() as historical:
        historical.setattr(cold.formation.rc1_cash_continuity, "capture", lambda *_: {})
        cold.acquire(root, final, CASH, client, source, mapper)
    seal = cold._receipt(root)
    proofs = receipt(extra, seal, deal, sample.ASSET)
    args = root, final, CASH, seal, extra, proofs
    if end < 300:
        with pytest.raises(PlanningRefused) as old:
            buyer.replay(*args)
        assert old.value.reason == "RC1_BUYER_SCOPE_UNPROVEN"
    study = buyer.replay(*args, study=buyer.ORIGIN_STUDY)
    assert study["study"] == "retrospective-cash-buyer-2"
    if end == 300:
        assert buyer.replay(*args) == dict(study, study="retrospective-cash-buyer-1")
    trail = study["result"]["trail"]
    mark = dict(action=rc1_actions.fingerprint("cash_mergers", deal), security=str(sample.ASSET.asset_id),
                signal=550.)
    if end < 300:
        mark.update(session=str(day))
    assert len(trail) == 127 and [m for row in trail for m in row["continued"]] == [mark]
    # The other 24 leaders close at 100 + index every day. Keep the original denominator.
    index = max(end, 299)
    price = 100 + index
    expected = price / (price - 40) * (24 + 550 / (100 + end)) / 25 - 1
    assert trail[index - 299]["observation"]["recent_r40"] == pytest.approx(expected, abs=1e-13)
    assert cold._receipt(root) == seal and not (root / cold.REPORT).exists()


@pytest.mark.parametrize("fault", ["first_rank", "dividend", "unnamed_today", "unnamed_prior"])
def test_no_early_mark_with_incomplete_scope(tmp_path, monkeypatch, fault):
    close = closing_calendar(DAYS[-1]).session_close(DAYS[-1]).to_pydatetime()
    monkeypatch.setattr(cold.inputs, "now", lambda: close + timedelta(hours=1))
    day = DAYS[259 if fault == "first_rank" else 260]
    deal = dict(sample.DEAL, effective_date=str(day), process_date=str(day))
    groups = dict(cash_mergers=[deal])
    other = dict(id=str(UUID(int=942)), process_date=str(day))
    if fault == "dividend":
        groups["cash_dividends"] = [dict(other, ex_date=str(day), symbol=sample.ASSET.ticker,
                                          cusip=deal["acquirer_cusip"])]
    if fault.startswith("unnamed"):
        when = DAYS[259] if fault == "unnamed_prior" else day
        groups["cash_mergers"].append(dict(other, effective_date=str(when), acquiree_symbol="OTHER"))
    data = panel()
    data.boundaries.update(buyer.rc1_history.action_index(groups))
    capture = rc1_actions.Capture(*action_window(DAYS[0], DAYS[-1]), groups)
    extra = tmp_path / "lookup"
    proofs = receipt(extra, SEAL, deal, sample.ASSET)
    with pytest.raises(PlanningRefused):
        buyer._prepare(tmp_path, data, capture, SEAL, extra, proofs, study=buyer.ORIGIN_STUDY)
    assert not data.continuing


def test_origin_use_requires_its_own_session_once():
    first, later = map(str, DAYS[299:301])
    approved = {(DAYS[299], "security"): "proof"}
    mark = dict(action="proof", security="security", session=first)
    for early, late in [([], []), ([mark, mark], []), ([dict(mark, session=later)], []),
                        ([dict(action="proof", security="security")], []), ([], [mark])]:
        result = dict(trail=[dict(session=first, continued=early), dict(session=later, continued=late)])
        with pytest.raises(PlanningRefused):
            buyer._consumed(result, approved, study=buyer.ORIGIN_STUDY)


def test_unknown_study_refused_before_loading_inputs():
    with pytest.raises(PlanningRefused):
        buyer.replay(None, DAYS[-1], CASH, SEAL, None, {}, study="unrecognized")


@pytest.mark.parametrize("slot", [0, 1])
def test_matching_counter_cannot_authorize_a_misplaced_use(slot):
    first, later = DAYS[299:301]
    rows = [dict(session=str(day), continued=[]) for day in (first, later)]
    rows[slot]["continued"].append(dict(action="proof", security="security", session=str(later)))
    with pytest.raises(PlanningRefused):
        buyer._consumed(dict(trail=rows), {(later, "security"): "proof"}, study=buyer.ORIGIN_STUDY)
