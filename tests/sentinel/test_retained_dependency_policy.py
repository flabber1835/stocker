"""Cross-release state encoding and current-window dependency falsifiers."""
from copy import deepcopy

import pytest

from sentinel.controller.machine import Controller
from sentinel.controller.owned_impairment import load as controller_config
from sentinel.core.kernel import _retained_state_inputs, advance_session
from sentinel.core.session import (
    FEED_DEPENDENCY_POLICY_V2, PublishedSession, SessionState)
from stock_strategy_shared.wealth_core.feed import Feed, SecuritySeries


OLD_IMAGE = "1b4bcbfc7587927b7dd8a098315a65802dd7691e"
OLD_STATE_HASH = "b2272afe7d894fd187eefaccd8f0e08126d024c7be8b1878acfa5e9b149f83a3"
OLD_STRATEGY = {
    "cash_distribution_policy": "FORWARD_CASH_DISTRIBUTIONS_V2",
    "controller_rule_sha256": "46e6f273278a50d613a6752c86a24f1f7323462c01812c93f8179ba96eceebc3",
    "data_semantics_source_sha256": "c9ea97a11425abc316466f6397fe03cdd881a2c2c979d8ba7eefeb751185bcb9",
    "eligibility_config_sha256": "9440981c84f897396f56ae86c8fb37cc3a9f8b4ba609fec279c31d28092894ed",
    "market_input_policy": "CURRENT_WINDOW_V1",
    "research_reference_source_sha256": "3fcf274dc5dba5b01ff3c637b62922f27c5dfe2e3b28e7f3a416e1bfeba09663",
    "startup_policy": "CURRENT_WINDOW_FORMATION_V1",
    "strategy": "sentinel-compact-champion-owned55-v1",
    "universe": "BROAD_SHARADAR_COMMON_EQUITY",
    "wealth_core_config_sha256": "b3a1d23c2790be568ee66c832719f83919427518948acb75c31fd1cad7e54745",
    "wealth_core_source_sha256": "8395c6af9c82c0c54e339d199edc3becdb80b4179d639319ef0b1570a7753b71",
}


def _old_state():
    controller = controller_config()
    state = SessionState.fresh(
        starting_cash=50000., controller=Controller(controller),
        strategy_identity=OLD_STRATEGY)
    state.wealth_core["security_cooldowns"] = {"EXITED": 3}
    state.feed["series"]["EXITED"] = vars(SecuritySeries(
        "EXITED", "OLD", "SID:EXITED"))
    state.last_known["EXITED"] = 10.
    return state


def test_predecessor_state_hash_survives_new_code():
    # Produced independently by the exact signed OLD_IMAGE runtime, with no DB.
    state = _old_state()
    encoded = state.to_dict()
    assert "feed_dependency_policy" not in encoded
    assert state.state_hash == OLD_STATE_HASH
    assert SessionState.from_dict(encoded).state_hash == OLD_STATE_HASH


def test_legacy_transition_retains_cooldown_anchor_and_mark():
    feed = Feed({})
    feed.series["EXITED"] = SecuritySeries("EXITED", "OLD", "SID:EXITED")
    image, marks = _retained_state_inputs(
        feed, {"EXITED": 10.}, {"security_cooldowns": {"EXITED": 3}}, [],
        {"selected": []}, OLD_STRATEGY, None)
    assert "EXITED" in image["series"]
    assert marks == {"EXITED": 10.}


def test_v2_state_keeps_selected_anchor_without_cooldown_price_state():
    state = _old_state()
    state.feed_dependency_policy = FEED_DEPENDENCY_POLICY_V2
    state.feed["series"].pop("EXITED")
    state.feed["series"]["WITNESS"] = vars(SecuritySeries(
        "WITNESS", "WIT", "SID:WITNESS"))
    state.median5["selected"] = ["WITNESS"]
    state.median5["selected_closes"] = {"WITNESS": 12.}
    encoded = state.to_dict()
    assert encoded["feed_dependency_policy"] == FEED_DEPENDENCY_POLICY_V2
    assert "EXITED" not in encoded["feed"]["series"]
    assert "EXITED" not in encoded["last_known"]
    assert "WITNESS" in encoded["feed"]["series"]
    restored = SessionState.from_dict(encoded)
    assert restored.to_dict() == encoded
    assert restored.state_hash == state.state_hash
    assert restored.wealth_core["security_cooldowns"] == {"EXITED": 3}

    # Losing the policy or the selected anchor must not look like a valid state.
    missing_policy = deepcopy(encoded)
    missing_policy.pop("feed_dependency_policy")
    with pytest.raises(ValueError, match="feed restart state lacks path-dependent anchors"):
        SessionState.from_dict(missing_policy)
    missing_selected = deepcopy(encoded)
    missing_selected["feed"]["series"].pop("WITNESS")
    with pytest.raises(ValueError, match="feed restart state lacks path-dependent anchors"):
        SessionState.from_dict(missing_selected)


@pytest.mark.parametrize("policy", ["UNKNOWN", "", 2])
def test_unknown_dependency_policy_refuses(policy):
    encoded = _old_state().to_dict()
    encoded["feed_dependency_policy"] = policy
    with pytest.raises(ValueError, match="invalid current-window feed dependency policy"):
        SessionState.from_dict(encoded)


def test_dependency_policy_cannot_be_attached_to_other_strategy():
    encoded = _old_state().to_dict()
    encoded["feed_dependency_policy"] = FEED_DEPENDENCY_POLICY_V2
    encoded["strategy_identity"]["market_input_policy"] = "OTHER"
    with pytest.raises(ValueError, match="invalid current-window feed dependency policy"):
        SessionState.from_dict(encoded)


def test_explicit_null_policy_cannot_relabel_legacy_state():
    encoded = _old_state().to_dict()
    encoded["feed_dependency_policy"] = None
    with pytest.raises(ValueError, match="explicit null current-window feed dependency policy"):
        SessionState.from_dict(encoded)


def test_pre_v5_envelope_cannot_claim_new_dependency_policy():
    encoded = _old_state().to_dict()
    encoded["version"] = 4
    encoded["feed_dependency_policy"] = FEED_DEPENDENCY_POLICY_V2
    with pytest.raises(ValueError, match="legacy production state cannot carry feed dependency policy"):
        SessionState.from_dict(encoded)


def test_new_state_refuses_legacy_feature_downgrade_before_transition():
    state = _old_state()
    state.feed_dependency_policy = FEED_DEPENDENCY_POLICY_V2
    state.feed["series"].clear()
    state.last_known.clear()
    published = PublishedSession(
        session="2026-11-30", data_version=1, bars=(), meta={}, sectors={},
        spy_closeadj=(), window_features={"schema": "sentinel.current-window-features/1"})
    with pytest.raises(ValueError, match="CURRENT_WINDOW_DEPENDENCY_POLICY_DOWNGRADE"):
        advance_session(state, published, controller_config=controller_config(),
                        strategy_identity=OLD_STRATEGY)
