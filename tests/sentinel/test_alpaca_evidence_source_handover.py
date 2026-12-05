"""The exact evidence successor preserves installed economics and original history."""
import hashlib
from pathlib import Path

import pytest
from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis

BASE = "61d7b1776949ac86fa89dd49308e27a0dc870ad2"
CLOSURE = "f2d3ab8c46ce7225dbde685b08061d0f0e99ed72411e3a596f34c067d92efc90"
ADDED = {"execution/evidence.py", "execution/alpaca_custody.py", "execution/alpaca_readiness.py"}
ECONOMICS = "72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6"


def test_exact_installed_boundary_and_economic_identity_are_preserved():
    profile = basis._profile()
    old = profile["retained_predecessors"][BASE]["files"]
    actual = admission._source_files(basis.PROFILE.parent)
    assert basis.ALPACA_EVIDENCE_PREDECESSOR_REVISION == BASE
    assert basis.RETAINED_PREDECESSORS[BASE] == (542, CLOSURE)
    assert len(old) == 542 and admission.source_closure(old) == CLOSURE
    released = profile["retained_predecessors"][basis.CASH_SCHEDULER_PREDECESSOR_REVISION]["files"]
    assert len(released) == 545 and set(released) - set(old) == ADDED
    assert admission.source_closure(released) == basis.RETAINED_PREDECESSORS[
        basis.CASH_SCHEDULER_PREDECESSOR_REVISION][1]
    assert len(actual) == 546 and set(actual) - set(released) == {"panel/cash_retry_callback.py"}
    assert set(old) <= set(actual)
    assert actual == {**profile["candidate_files"], basis._SELF: hashlib.sha256(Path(basis.__file__).read_bytes()).hexdigest()}
    assert basis.predecessor_view(actual, previous=old) == old
    assert profile["authority_effect"] == "NONE"
    assert economic_manifest.identity(schema="sentinel.alpaca-evidence-proof/1")["sha256"] == ECONOMICS


@pytest.mark.parametrize("name", sorted(ADDED | {"execution/alpaca_cash_amendments.py", "paper/cash.py",
                                             "panel/cash_retry_callback.py"}))
@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_new_or_adjacent_unsealed_source_cannot_borrow_installed_identity(name, damage):
    previous = basis._profile()["retained_predecessors"][BASE]["files"]
    actual = admission._source_files(basis.PROFILE.parent)
    if damage == "changed": actual[name] = "f" * 64
    else: actual.pop(name)
    assert basis.predecessor_view(actual, previous=previous) is actual
