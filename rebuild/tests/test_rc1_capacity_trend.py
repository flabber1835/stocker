import json
from unittest.mock import Mock

import pytest

from deploy import rc1_capacity as capacity


GIB = 1024**3


@pytest.mark.parametrize("index", [0, 1])
def test_predicts_both_volumes_after_one_week(tmp_path, monkeypatch, index):
    check = Mock()
    monkeypatch.setattr(capacity, "check", check)
    for day in (1, 2, 3, 4, 6, 7, 8, 9):
        free = [64 * GIB, 64 * GIB]
        free[index] = (48 - day) * GIB
        check.return_value = tuple(free)
        assert capacity.trend(tmp_path, "c", day) is (day >= 8)
        check.assert_called_with(tmp_path, 0, expected="c")
    check.side_effect = OSError("current disk warning")
    with pytest.raises(OSError):
        capacity.trend(tmp_path, "c", 9)


def test_transient_dip_ages_out_and_repeat_reading_does_not_replace(tmp_path, monkeypatch):
    history = tmp_path / ".stocker-rc1-space-c.json"
    for day in range(1, 41):
        sample = (11 if day == 26 else 18) * GIB
        monkeypatch.setattr(capacity, "check", Mock(return_value=(sample, 21 * GIB)))
        assert not capacity.trend(tmp_path, "c", day)
    assert history.stat().st_mode & 0o777 == 0o600
    before = history.read_bytes()
    assert [row[0] for row in json.loads(before)] == list(range(11, 41))
    monkeypatch.setattr(capacity, "check", Mock(return_value=(12 * GIB, 16 * GIB)))
    assert not capacity.trend(tmp_path, "c", 40)
    assert history.read_bytes() == before
    assert not capacity.trend(tmp_path, "c", 71)
    assert json.loads(history.read_bytes()) == [[71, 12 * GIB, 16 * GIB]]


@pytest.mark.parametrize("text", ["[]", "[", "null", "[[9,1,2]]", "[[1,2,3],[1,2,3]]", "[[1,true,2]]", "x" * 4097])
def test_preserves_bad_history(tmp_path, monkeypatch, text):
    monkeypatch.setattr(capacity, "check", Mock(return_value=(12 * GIB, 16 * GIB)))
    history = tmp_path / ".stocker-rc1-space-c.json"
    history.write_text(text)
    history.chmod(0o600)
    with pytest.raises(ValueError):
        capacity.trend(tmp_path, "c", 8)
    assert history.read_text() == text


def test_preserves_unknown_and_interrupted_work(tmp_path, monkeypatch):
    monkeypatch.setattr(capacity, "check", Mock(return_value=(12 * GIB, 16 * GIB)))
    history = tmp_path / ".stocker-rc1-space-c.json"
    other = tmp_path / "other"
    other.write_text("[[7,1,2]]")
    other.chmod(0o600)
    history.symlink_to(other)
    with pytest.raises(ValueError):
        capacity.trend(tmp_path, "c", 8)
    assert history.is_symlink() and other.read_text() == "[[7,1,2]]"
    history.unlink()
    pending = history.with_suffix(".pending")
    pending.write_text("interrupted")
    with pytest.raises(ValueError):
        capacity.trend(tmp_path, "c", 8)
    assert pending.read_text() == "interrupted" and not history.exists()
