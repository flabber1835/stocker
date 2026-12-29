"""Only counts and the first due date leave the private payment record."""

from datetime import date
from types import SimpleNamespace as NS

import pytest

from deploy import aegis_paper_host as host


@pytest.mark.parametrize("action", ["open", "recover"])
def test_public_pending_count_and_first_due_date(action):
    rights = (NS(payable=date(2027, 1, 5)), NS(payable=date(2026, 12, 30)))
    report = host.paper._payments(dict(status="verified", filled=2), NS(max_rights=rights))
    sanitized = host._report(action, report)
    assert sanitized == dict(status="verified", opening=str(host.DAY), filled=2,
                             pending_payments=2, earliest_payment="2026-12-30")
    assert "earliest_payment" not in host._report(action, dict(report, pending_payments=0))
    for value in ("2026-02-31", "20261230", "private", 1, None):
        assert "earliest_payment" not in host._report(action, dict(report, earliest_payment=value))
    assert host.paper._payments({}, NS(max_rights=())) == {}
