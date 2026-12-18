"""An independent digest is required even for a locally plausible lookup."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from unittest.mock import Mock
from uuid import UUID

import pytest

from stocker_batch import rc1_actions, rc1_buyer_evidence as proof
from stocker_batch.planning import PlanningRefused
from test_figi import BRK, asset


SEAL = "a" * 64
EVENT = dict(id=str(UUID(int=42)), effective_date="2024-06-06", process_date="2024-06-07",
             acquirer_symbol=BRK.ticker, acquirer_cusip="594918104",
             acquiree_symbol="OTH", acquiree_cusip="037833100")


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "sidecar"
    path.mkdir(mode=0o700)
    return path


def test_explicit_query_and_offline_verification(root):
    lookup = Mock(return_value=asset())
    start = datetime.now(timezone.utc)
    digest = proof.capture(root, SEAL, EVENT, BRK, lookup)
    lookup.assert_called_once_with("/v2/assets/594918104")
    path, = root.iterdir()
    assert digest == sha256(path.read_bytes()).hexdigest()
    saved = json.loads(path.read_bytes())
    assert saved["response"] == asset() and saved["inputs"] == SEAL
    assert start <= datetime.fromisoformat(saved["received"]) <= datetime.now(timezone.utc)
    assert proof.verify(root, SEAL, EVENT, BRK, digest) == rc1_actions.fingerprint("cash_mergers", EVENT)
    with pytest.raises(PlanningRefused):
        proof.verify(root, SEAL, EVENT, BRK, "0" * 64)
    for seal, row in [("b" * 64, EVENT), (SEAL, dict(EVENT, effective_date="2024-06-05")),
                      (SEAL, dict(EVENT, acquiree_symbol="OTHER")), (SEAL, dict(EVENT, id=str(UUID(int=99))))]:
        with pytest.raises(PlanningRefused):
            proof.verify(root, seal, row, BRK, digest)


@pytest.mark.parametrize("change", [
    dict(cusip="037833100"), dict(exchange="NASDAQ"), dict(symbol="BRK/B"), dict(id=str(UUID(int=2))),
    dict(status="inactive"), {"class": "crypto"}, dict(error="missing"), dict(errors=[]),
])
def test_lookup_must_identify_the_exact_buyer(root, change):
    with pytest.raises(PlanningRefused):
        proof.capture(root, SEAL, EVENT, BRK, lambda _: asset() | change)
    assert not list(root.iterdir())


@pytest.mark.parametrize("change", [
    dict(id=str(UUID(int=0))), dict(acquirer_cusip="594918109"), dict(acquirer_symbol="OTH"),
    dict(effective_date="2024-06-08"), dict(ex_date="2024-06-05"),
    dict(acquiree_symbol=None), dict(acquiree_symbol=BRK.ticker), dict(acquiree_symbol=" OTHER"),
    dict(acquiree_cusip="594918104"), dict(acquiree_cusip=None), dict(acquiree_cusip="037833101"),
])
def test_invalid_scope_before_lookup(root, change):
    with pytest.raises(PlanningRefused):
        proof.capture(root, SEAL, EVENT | change, BRK, lambda _: pytest.fail("unexpected lookup"))


@pytest.mark.parametrize("change", [
    dict(version="daily"), dict(path="/v2/assets/037833100"), dict(action="c" * 64),
    dict(received="2024-06-06T10:00:00+00:00"), dict(received="2099-01-01T00:00:00+00:00"),
    dict(received="2024-06-07T12:00:00"), dict(received="2024-06-07T12:00:00-04:00"),
    dict(response=asset(key=7)),
])
def test_rehashed_receipt_cannot_change_scope_identity_or_timing(root, change):
    digest = proof.capture(root, SEAL, EVENT, BRK, lambda _: asset())
    path, = root.iterdir()
    raw = proof.postgres.canonical_json(json.loads(path.read_bytes()) | change)
    path.write_bytes(raw)
    for expected in (digest, sha256(raw).hexdigest()):
        with pytest.raises(PlanningRefused):
            proof.verify(root, SEAL, EVENT, BRK, expected)


def test_interruption_and_no_overwrite(root):
    lookup = Mock(side_effect=[TimeoutError, asset(cusip="594918104")])
    with pytest.raises(TimeoutError):
        proof.capture(root, SEAL, EVENT, BRK, lookup)
    with pytest.raises(PlanningRefused):
        proof.verify(root, SEAL, EVENT, BRK, "0" * 64)
    digest = proof.capture(root, SEAL, EVENT, BRK, lookup)
    with pytest.raises(PlanningRefused):
        proof.capture(root, SEAL, EVENT, BRK, lookup)
    assert lookup.call_count == 2
    path, = root.iterdir()
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(PlanningRefused):
        proof.verify(root, SEAL, EVENT, BRK, digest)


@pytest.mark.parametrize("marker", ["start.gz", "paired.json", "request.json", "inputs.sha256"])
def test_original_study_may_not_supply_the_supplement(root, marker):
    digest = proof.capture(root, SEAL, EVENT, BRK, lambda _: asset())
    (root.parent / marker).write_text(SEAL)
    with pytest.raises(PlanningRefused):
        proof.verify(root, SEAL, EVENT, BRK, digest)


def test_sidecar_must_be_private_and_outside_the_original_seal(root):
    lookup = Mock()
    root.chmod(0o755)
    with pytest.raises(PlanningRefused):
        proof.capture(root, SEAL, EVENT, BRK, lookup)
    root.chmod(0o700)
    (root.parent / "inputs.sha256").write_text(SEAL)
    with pytest.raises(PlanningRefused):
        proof.capture(root, SEAL, EVENT, BRK, lookup)
    lookup.assert_not_called()
