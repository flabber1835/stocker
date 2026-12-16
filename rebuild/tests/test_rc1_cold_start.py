from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from stocker_batch import rc1_cold_start as cold
from stocker_batch import rc1_formation_inputs as inputs
from stocker_batch.planning import PlanningRefused, closing_calendar
from test_figi_cache import YES, NO
from test_rc1_formation import CASH, DAYS, D, panel
from test_rc1_formation_inputs import listing


DAY = DAYS[-1]


@pytest.fixture
def environment(tmp_path, monkeypatch):
    clock = closing_calendar(DAY).session_close(DAY).to_pydatetime() + timedelta(hours=1)
    monkeypatch.setattr(inputs, "now", lambda: clock)
    provider, source, mapper = listing(), object(), Mock()
    mapper.lookup.return_value = (YES, NO)
    monkeypatch.setattr(cold.alpaca_paper, "client_from_environment", lambda: provider)
    monkeypatch.setattr(cold.rc1_online, "Source", lambda: source)
    monkeypatch.setattr(cold.figi, "Mapper", lambda: mapper)
    read = Mock(return_value=panel())
    monkeypatch.setattr(cold.formation, "panel", read)
    return tmp_path / "run", provider, source, mapper, read


def offline(monkeypatch):
    for cls, name in [(cold.alpaca_paper, "client_from_environment"),
                      (cold.rc1_online, "Source"), (cold.figi, "Mapper")]:
        monkeypatch.setattr(cls, name, lambda: pytest.fail("network dependency"))


def test_run_new_directory_then_independently_verify(environment, monkeypatch, capsys):
    root, client, source, mapper, read = environment
    args = [str(DAY), str(root), "--cash", str(CASH)]
    assert cold.main(args) == 0
    done = json.loads(capsys.readouterr().out)
    assert done["status"] == "formed" and done["closes"] == 127 and done["holdings"]
    assert read.call_args_list[0].args[-2:] == (source, client)
    assert len(read.call_args_list[1].args) == 3
    assert client.request.call_count == 2
    payload = json.loads((root / cold.REPORT).read_bytes())
    assert payload["capital"] == "125000" and payload["inputs"] == done["inputs"]
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH)
    assert cold.run(root.with_name("second"), DAY, CASH)["status"] == "formed"
    assert client.account.call_count == mapper.lookup.call_count == 2
    offline(monkeypatch)
    assert cold.main(args + ["--verify"]) == 0
    assert json.loads(capsys.readouterr().out) == {**done, "status": "verified"}
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH, resume=True)


def test_interrupted_run_resumes_only_bound_inputs(environment, monkeypatch):
    root, client, source, mapper, read = environment
    read.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        cold.run(root, DAY, CASH)
    assert not (root / cold.SEAL).exists()
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH + 1, resume=True)
    read.side_effect = None
    cold.acquire(root, DAY, CASH, client, source, mapper, resume=True)
    mapper.lookup.assert_called_once()
    offline(monkeypatch)
    read.reset_mock()
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH, verify=True)
    read.assert_not_called()
    assert not (root / cold.REPORT).exists()
    assert cold.run(root, DAY, CASH, resume=True)["status"] == "formed"


def test_seal_requires_unchanged_identities(environment):
    root, client, *_ = environment
    rows = client.request.return_value
    client.request.side_effect = [rows, rows[:1]]
    with pytest.raises(PlanningRefused, match="stable identities"):
        cold.run(root, DAY, CASH)
    assert not (root / cold.SEAL).exists()


def test_seal_and_published_bytes_are_checked(environment):
    root, *_ = environment
    cold.run(root, DAY, CASH)
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH + 1, verify=True)
    report = root / cold.REPORT
    report.write_bytes(b"corrupt")
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, CASH, verify=True)
    assert report.read_bytes() == b"corrupt"
    (root / "quotes" / "extra").write_bytes(b"supplement")
    with pytest.raises(PlanningRefused):
        cold._receipt(root)


def test_changed_during_replay_fails(environment, monkeypatch):
    root, client, source, mapper, _ = environment
    cold.acquire(root, DAY, CASH, client, source, mapper)
    replay = cold.formation.replay

    def modified(*args):
        (root / "actions" / "added").touch()
        return replay(*args)

    monkeypatch.setattr(cold.formation, "replay", modified)
    with pytest.raises(PlanningRefused):
        cold.qualify(root, DAY, CASH)
    assert not (root / cold.REPORT).exists()


def test_divergence_and_concurrent_qualification_fail(environment, monkeypatch):
    root, client, source, mapper, _ = environment
    cold.acquire(root, DAY, CASH, client, source, mapper)
    with cold._locked(root), pytest.raises(BlockingIOError):
        cold.qualify(root, DAY, CASH)
    monkeypatch.setattr(cold.formation, "replay", Mock(side_effect=[{}, {"changed": True}]))
    with pytest.raises(PlanningRefused, match="entire formation"):
        cold.qualify(root, DAY, CASH)
    assert not (root / cold.REPORT).exists()


@pytest.mark.parametrize("cash", ["0", "-1", "NaN", "Infinity", "1e1000000"])
def test_bad_capital_cannot_start(environment, cash):
    root, client, *_ = environment
    with pytest.raises(PlanningRefused):
        cold.run(root, DAY, D(cash))
    assert not root.exists()
    client.account.assert_not_called()
