"""Local-only Testudo installation scope."""

import pytest

from deploy import testudo_release as release


def test_access_only_adds_the_new_peer_pair_once():
    original = (b"local postgres rc1_owner peer map=rc1\nlocal planning rc1_shadow peer map=rc1\n"
                b"local paper rc1_paper peer map=rc1\n")
    expected = original + b"local testudo_shadow rc1_shadow peer map=rc1\n"
    assert release.access(original) == release.access(expected) == expected
    for changed in (original + b"# unexpected\n", expected * 2, b"", original.replace(b"shadow", b"paper")):
        with pytest.raises(ValueError):
            release.access(changed)


def test_single_catchup_orders_jobs_without_requiring_success():
    units = release.render("a"*40)
    assert len(units) == 7 and b"TESTUDO-ATTENTION" in units["testudo-attention.service"]
    timer = units["testudo-check.timer"].decode()
    assert "OnCalendar=Mon..Fri *-*-* 17,19,21,23:05:00 America/New_York" in timer
    assert "Persistent=true" in timer
    for action, prev in (("close", "stocker-rc1-db"), ("backup", "testudo-close"), ("check", "testudo-backup")):
        service = units[f"testudo-{action}.service"].decode()
        assert f"After={prev}.service" in service and f"Wants={prev}.service" in service
        assert "Requires=" not in service and "TimeoutStartSec=15min" in service
        assert "OnFailure=testudo-attention.service" in service
        assert "UMask=0077" in service and "NoNewPrivileges=yes" in service
        assert "EnvironmentFile" not in service and service.count("ExecStart=") == 1
        assert "ExecStart=/usr/bin/env -i " in service
        assert service.endswith(f" -IB {release.directory('a'*40)}/rebuild/deploy/testudo_host.py {action}\n")
    for bad in ("a"*39, "../etc", "0"*40+"\n", "A"*40):
        with pytest.raises(ValueError):
            release.render(bad)


def test_retry_is_a_separate_non_trading_timer():
    units = release.render("a"*40)
    timer = units["testudo-repair.timer"]
    assert b"OnCalendar=Mon..Fri *-*-* 17,18,20,22:25:00 America/New_York" in timer
    assert b"Persistent=true" in timer
    retry = units["testudo-repair.service"].decode()
    assert "After=stocker-rc1-db.service stocker-rc1-capture.service" in retry
    assert "Before=testudo-close.service" in retry and "Wants=testudo-close" not in retry
    assert retry.endswith(f" -IB {release.directory('a'*40)}/rebuild/deploy/testudo_retry.py\n")
    assert "EnvironmentFile" not in retry and "TimeoutStartSec=15min" in retry
