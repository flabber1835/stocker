from dataclasses import asdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path

from stocker_batch.alpaca_close import ranked_admission
from stocker_batch.planning import Position, ShadowOpening, V5_SLOTS
from stocker_batch.ranking import FrozenRanking, RankCooldown, select_candidate


FIXTURES = Path(__file__).with_name("fixtures")


def frame_data() -> dict:
    return json.loads((FIXTURES / "v5-ranking.json").read_bytes())


def test_offline_selection_replays_pinned_median5_witness():
    raw = (FIXTURES / "v5-ranking.json").read_bytes()
    expected = json.loads((FIXTURES / "v5-ranking.expected.json").read_bytes())
    assert expected["reference_commit"] == "1b965da16d7e4b2b40288bfec0593ab741c7b21b"
    assert expected["fixture_sha256"] == hashlib.sha256(raw).hexdigest()

    def check(name, data):
        frame = FrozenRanking.model_validate(data)
        assert json.loads(json.dumps(asdict(select_candidate(frame)))) == expected[name]

    issuer = json.loads(raw)
    check("issuer", issuer)
    history = json.loads(raw)
    for day in history["previous"]:
        day["order"] = list("CBAD")
    check("history", history)
    cooldown = json.loads(raw)
    cooldown["securities"]["C"]["cooling_down"] = True
    check("cooldown", cooldown)


def test_issuer_veto_does_not_promote_a_candidate_across_cutoff():
    data = frame_data()
    for index in range(23):
        name = f"UP{index:02d}"
        data["securities"][name] = {"ticker": name, "issuer_id": name, "raw_close": "100",
                                     "signals": {"momentum": 0.6, "recent": -0.1, "volatility": 0.2, "score": 1}}
    decision = select_candidate(FrozenRanking.model_validate(data))
    assert len(decision.durable_order) == 25 and decision.durable_order[:2] == ("A", "B")
    assert decision.fresh_order == ("A",)
    assert decision.rejected == (("A", "ISSUER_CONFLICT"),) and decision.selected is None


def test_ranking_can_skip_an_unaffordable_candidate_and_hold_cash_without_a_winner():
    data = frame_data()
    data["securities"]["C"]["raw_close"] = "101"
    frame = FrozenRanking.model_validate(data)
    decision = select_candidate(frame, affordable=lambda close: close <= Decimal("100"))
    assert decision.rejected == (("A", "ISSUER_CONFLICT"), ("C", "REJECT_INSUFFICIENT_CASH"))
    assert decision.selected == "D"
    assert select_candidate(frame, affordable=lambda close: False).selected is None

    data["formation_started"] = False
    forming = select_candidate(FrozenRanking.model_validate(data))
    assert forming.durable_order == ("A", "B", "C", "D") and forming.selected is None


def test_the_slot_vacated_at_this_open_is_still_in_cooldown():
    frame = FrozenRanking.model_validate(frame_data())
    position = Position(shares="1", peak_signal_close="100", sessions_held=5, review_completed=False)
    retained = {f"S{i:02}": position for i in range(V5_SLOTS - 1)}
    marks = dict.fromkeys(retained, Decimal("100"))
    cash = Decimal("25000")

    cooldown = RankCooldown(tickers=("SOLD",), fallback_tickers=("SOLD",))
    candidate, history = ranked_admission(frame, ShadowOpening(cash, retained), marks, cooldown, {})
    assert candidate is None and history.orders[-1].order == tuple("ABCD")
    retained.pop("S00")
    assert ranked_admission(frame, ShadowOpening(cash, retained), marks, cooldown, {})[0] == "CHARLIE"


def test_ranked_admission_counts_unsettled_dividends_in_nav_and_not_in_cash():
    data = frame_data()
    data["securities"]["C"]["raw_close"] = "50"
    frame = FrozenRanking.model_validate(data)
    holding = Position(shares="999", peak_signal_close="100", sessions_held=5, review_completed=False)
    opening = ShadowOpening(Decimal("100.01"), {"HELD": holding})
    marks = {"HELD": Decimal("100")}
    cooldown = RankCooldown()
    assert ranked_admission(frame, opening, marks, cooldown, {})[0] == "CHARLIE"
    candidate, history = ranked_admission(frame, opening, marks, cooldown, {"HELD": Decimal(20)})
    assert candidate is None and history.orders[-1].order == tuple("ABCD")
