"""Optional system signals remain account-scoped, bounded and advisory."""
import asyncio
from datetime import date, datetime, timezone
import json
import os
from types import SimpleNamespace

import pytest
from pydantic import SecretStr, ValidationError

from sentinel.execution.alpaca_readiness import (
    AlpacaSystemReadiness, EodSignal, ReadinessObservation, ReadinessScope, ORIGIN)
from sentinel.execution.guarded import BrokerAuthorityRefused
from tests.sentinel.test_alpaca_boundary_overlay import ACCOUNT_UUID

DAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 5, 8, tzinfo=timezone.utc)
SCOPE = ReadinessScope(origin=ORIGIN, account_uuid=ACCOUNT_UUID,
    account_number="paper-fixture", qualification_sha256="a" * 64)


def signal(kind, n=1, **changes):
    return dict(event_id=f"01{n:024d}", at="2026-12-05T06:00:00Z", type=kind,
                system_date="2026-12-04", description="source synchronization", **changes)


class Response:
    def __init__(self, rows, status=200, hang=False):
        self.rows, self.status_code, self.hang = rows, status, hang
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False
    async def aiter_lines(self):
        for row in self.rows:
            yield "data: " + json.dumps(row)
            yield ""
        if self.hang: await asyncio.sleep(30)


class Provider:
    def __init__(self, rows, status=200, hang=False):
        self.response, self.calls = Response(rows, status, hang), []
    def AsyncClient(self, **options):
        self.calls.append(("OPTIONS", options))
        return self
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False
    def stream(self, method, url, **options):
        self.calls.append((method, url, options))
        return self.response


def run(rows, *, changed=False, status=200, hang=False, budget=1):
    provider = Provider(rows, status, hang)
    source = AlpacaSystemReadiness(SCOPE, SecretStr("system-key"), SecretStr("system-secret"),
        http_provider=lambda:provider)
    calls = []
    async def identity():
        calls.append(1)
        return SimpleNamespace(broker="alpaca", account_id="paper-fixture",
            raw={"id": "changed" if changed and len(calls) > 1 else ACCOUNT_UUID})
    result = asyncio.run(source.observe(identify_account=identity, system_date=DAY,
        through=NOW, timeout_seconds=budget))
    return result, provider, calls


def test_unconfigured_source_never_reads_network_or_borrows_trading_credentials():
    assert AlpacaSystemReadiness.from_environment({"ALPACA_API_KEY":"ordinary", "ALPACA_SECRET_KEY":"ordinary"}) is None
    with pytest.raises(ValueError):
        AlpacaSystemReadiness.from_environment({"SENTINEL_ALPACA_SYSTEM_API_KEY":"partial"})


def test_positive_signals_are_bracketed_and_cannot_grant_financial_readiness():
    balance = signal("eod_balances_ready")
    result, provider, calls = run([balance, balance, signal("eod_positions_ready", 2)])
    assert result.status == "OBSERVED" and len(result.signals) == 2 and len(calls) == 2
    assert result.authority == "ADVISORY_ONLY" and result.financial_ready is False
    options, request = provider.calls
    assert options[1]["auth"] == ("system-key", "system-secret")
    assert options[1]["follow_redirects"] is False
    assert request[0:2] == ("GET", ORIGIN + "/v2/events/system")
    assert "system-secret" not in result.model_dump_json()
    with pytest.raises(ValidationError):
        ReadinessObservation.model_validate(dict(result.model_dump(), financial_ready=True))


def test_foreign_origin_and_changed_account_never_earn_an_observation():
    with pytest.raises(ValidationError):
        ReadinessScope.model_validate(dict(SCOPE.model_dump(), origin="https://paper-api.alpaca.markets"))
    with pytest.raises(ValueError):
        AlpacaSystemReadiness(SCOPE.model_copy(update={"origin":"https://foreign.example"}), SecretStr("k"), SecretStr("s"))
    with pytest.raises(BrokerAuthorityRefused):
        run([signal("eod_balances_ready"), signal("eod_positions_ready", 2)], changed=True)


@pytest.mark.parametrize("status", [401, 403])
def test_missing_entitlement_is_explicit_without_claiming_readiness(status):
    result, _, _ = run([], status=status)
    assert result.status == "UNAVAILABLE" and result.reason == "SOURCE_DENIED" and result.signals == ()


def test_missing_delayed_and_unfinished_readiness_never_becomes_a_cash_amount():
    older = dict(signal("eod_balances_ready"), system_date="2026-12-03")
    result, _, _ = run([older])
    assert result.status == "PENDING" and result.signals == ()
    result, _, _ = run([signal("eod_balances_ready")], hang=True, budget=0.01)
    assert result.reason == "SOURCE_UNAVAILABLE" and result.signals == ()


def test_changed_native_event_is_a_source_conflict():
    original = signal("eod_balances_ready")
    result, _, _ = run([original, dict(original, description="changed"), signal("eod_positions_ready", 2)])
    assert result.reason == "SOURCE_CONFLICT" and result.signals == ()


def test_history_inventory_is_bounded():
    result, _, _ = run([{"type":"unrelated"}] * 513)
    assert result.status == "PENDING" and result.signals == ()


def test_optional_system_scope_and_credentials_are_confined_to_the_authorized_cli_role():
    from pathlib import Path
    import yaml
    repository = Path(os.environ.get("SENTINEL_REPO_ROOT") or Path(__file__).resolve().parents[2])
    compose = yaml.safe_load((repository / "docker-compose.sentinel-automation.yml").read_text())
    names = {"SENTINEL_ALPACA_SYSTEM_READINESS_SCOPE", "SENTINEL_ALPACA_SYSTEM_API_KEY", "SENTINEL_ALPACA_SYSTEM_SECRET_KEY"}
    owners = {role for role, service in compose["services"].items()
              if names & set(service.get("environment", {}))}
    assert owners == {"sentinel-authorized-cli"}
    environment = compose["services"]["sentinel-authorized-cli"]["environment"]
    assert {name: environment[name] for name in names} == {name: "${" + name + ":-}" for name in names}
