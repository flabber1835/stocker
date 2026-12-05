"""An activation-owner restart cannot grant the pending source a later window."""
from datetime import datetime, timedelta, timezone
import sys
import os
from pathlib import Path

import pytest

SCRIPTS = Path(os.environ.get("SENTINEL_REPO_ROOT") or Path(__file__).resolve().parents[2]) / "scripts"
_path_before = list(sys.path)
try:
    sys.path.insert(0, str(SCRIPTS))
    from sentinel_preparation_wait import retain_deadline
finally:
    sys.path[:] = _path_before

NOW = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)
SUBJECT = dict(installation_sha256="a" * 64, source_commit="b" * 40, decision_session="2026-12-04")


def test_restart_and_changed_reason_keep_the_first_cutoff(tmp_path):
    request = tmp_path / "activation-request.json"
    first = NOW + timedelta(hours=1)
    assert retain_deadline(request, cutoff=first, **SUBJECT) == first
    original = (tmp_path / "preparation-wait-deadline.json").read_bytes()
    assert retain_deadline(request, cutoff=first + timedelta(days=1), **SUBJECT) == first
    assert retain_deadline(request, cutoff=NOW, **SUBJECT) == NOW
    assert (tmp_path / "preparation-wait-deadline.json").read_bytes() == original


@pytest.mark.parametrize("field,value", [("source_commit", "c" * 40),
    ("installation_sha256", "c" * 64), ("decision_session", "2026-12-07")])
def test_another_subject_cannot_inherit_or_reset_a_wait(tmp_path, field, value):
    request = tmp_path / "activation-request.json"
    retain_deadline(request, cutoff=NOW, **SUBJECT)
    with pytest.raises(ValueError, match="original subject"):
        retain_deadline(request, cutoff=NOW + timedelta(days=1), **dict(SUBJECT, **{field:value}))


def test_corrupt_or_aliased_deadline_is_not_availability(tmp_path):
    request = tmp_path / "activation-request.json"
    retained = tmp_path / "preparation-wait-deadline.json"
    retained.write_text('{"schema":"other"}')
    with pytest.raises(ValueError):
        retain_deadline(request, cutoff=NOW, **SUBJECT)


def test_alias_cannot_reset_or_supply_the_original_wait(tmp_path):
    elsewhere = tmp_path / "outside.json"
    elsewhere.write_text('{"schema":"other"}')
    (tmp_path / "preparation-wait-deadline.json").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="aliased"):
        retain_deadline(tmp_path/"activation-request.json", cutoff=NOW, **SUBJECT)


def test_removed_restart_cap_is_detected(tmp_path):
    import inspect
    import sentinel_preparation_wait as waits
    source = inspect.getsource(waits.retain_deadline)
    guard = "return min(cutoff, original)"
    assert source.count(guard) == 1
    namespace = {}
    exec(compile(source.replace(guard, "return cutoff"), "<removed-original-cutoff>", "exec"),
         waits.__dict__, namespace)
    request = tmp_path / "activation-request.json"
    assert waits.retain_deadline(request, cutoff=NOW, **SUBJECT) == NOW
    with pytest.raises(AssertionError):
        assert namespace["retain_deadline"](request, cutoff=NOW + timedelta(hours=1), **SUBJECT) == NOW
