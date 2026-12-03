"""The composed repair authenticates every current module and both original PRs."""
from pathlib import Path
import hashlib

import pytest

from sentinel import economic_manifest, runtime_admission as admission, url_selected_source_basis as basis
from tests.support.retained_source import SIX_AREA, OPENING, INSTALLED, retained_source


def test_composed_inventory_preserves_economics_and_both_original_campaigns():
    profile = basis._profile()
    actual = admission._source_files(basis.PROFILE.parent)
    assert len(actual) == 542
    assert actual == {**profile['candidate_files'], basis._SELF:
        hashlib.sha256(Path(basis.__file__).read_bytes()).hexdigest()}
    for revision in (SIX_AREA, OPENING, INSTALLED):
        old = profile['retained_predecessors'][revision]['files']
        assert basis.predecessor_view(actual, previous=old) == old
        assert (len(old), admission.source_closure(old)) == basis.RETAINED_PREDECESSORS[revision]
    assert economic_manifest.identity(schema='sentinel.dec03-composed-close-proof/1')['sha256'] == (
        '72c5617c1aa37d69f00375f4cc4b6105b1f79c3f2d078a37f3383dd7678797c6')


def test_a_retained_sample_cannot_bypass_an_incomplete_current_inventory(monkeypatch):
    actual = admission._source_files(basis.PROFILE.parent)
    actual.pop('panel/verification_service.py')
    monkeypatch.setattr(admission, '_source_files', lambda _: actual)
    with pytest.raises(AssertionError):
        retained_source(SIX_AREA, 'panel/verification_service.py')
