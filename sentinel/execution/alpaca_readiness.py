"""Optional Broker-API system observations. They confer no financial readiness."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import os
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from sentinel.execution.evidence import BrokerEvidencePending
from sentinel.execution.guarded import BrokerAuthorityRefused

ORIGIN = "https://broker-api.sandbox.alpaca.markets"
SIGNALS = frozenset({"eod_balances_ready", "eod_positions_ready"})
_SCOPE = "SENTINEL_ALPACA_SYSTEM_READINESS_SCOPE"
_KEY = "SENTINEL_ALPACA_SYSTEM_API_KEY"
_SECRET = "SENTINEL_ALPACA_SYSTEM_SECRET_KEY"


class ReadinessScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    origin: Literal["https://broker-api.sandbox.alpaca.markets"]
    account_uuid: str
    account_number: str = Field(min_length=1, max_length=128)
    qualification_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("account_uuid")
    @classmethod
    def canonical_uuid(cls, value):
        if str(UUID(value)) != value or UUID(value).int == 0:
            raise ValueError("system observation needs the exact native account")
        return value


class EodSignal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    event_id: str = Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
    at: datetime
    type: Literal["eod_balances_ready", "eod_positions_ready"]
    system_date: date
    description: str = Field(default="", max_length=1024)

    @field_validator("at")
    @classmethod
    def utc(cls, value):
        if value.utcoffset() != timedelta(0):
            raise ValueError("system event requires a UTC clock")
        return value


class ReadinessObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    authority: Literal["ADVISORY_ONLY"] = "ADVISORY_ONLY"
    financial_ready: Literal[False] = False
    status: Literal["OBSERVED", "PENDING", "UNAVAILABLE"]
    reason: Literal["SIGNALS_OBSERVED", "SIGNALS_PENDING", "SOURCE_UNAVAILABLE", "SOURCE_DENIED", "SOURCE_CONFLICT"]
    account_uuid: str
    system_date: date
    observed_at: datetime
    qualification_sha256: str
    signals: tuple[EodSignal, ...] = ()

    @model_validator(mode="after")
    def coherent(self):
        kinds = {signal.type for signal in self.signals}
        if (self.observed_at.utcoffset() != timedelta(0)
                or len(kinds) != len(self.signals) or len(self.signals) > 2
                or any(signal.system_date != self.system_date or signal.at > self.observed_at for signal in self.signals)
                or self.status == "OBSERVED" and (kinds != SIGNALS or self.reason != "SIGNALS_OBSERVED")
                or self.status != "OBSERVED" and (kinds == SIGNALS or self.reason == "SIGNALS_OBSERVED")
                or self.reason in {"SOURCE_DENIED", "SOURCE_CONFLICT", "SOURCE_UNAVAILABLE"} and self.signals):
            raise ValueError("system observation does not match its dated positive evidence")
        return self


class AlpacaSystemReadiness:
    """A separately configured, account-bracketed positive observation source."""

    def __init__(self, scope: ReadinessScope, key: SecretStr, secret: SecretStr, *, http_provider=None):
        if scope.origin != ORIGIN:
            raise ValueError("system observation origin is not the qualified sandbox")
        self.scope, self._key, self._secret = scope, key, secret
        self._http_provider = http_provider

    @classmethod
    def from_environment(cls, env=None, *, http_provider=None):
        values = os.environ if env is None else env
        selected = [str(values.get(name, "")).strip() for name in (_SCOPE, _KEY, _SECRET)]
        if not any(selected):
            return None
        if not all(selected):
            raise ValueError("system readiness requires its separate scope and read credentials")
        return cls(ReadinessScope.model_validate_json(selected[0]), SecretStr(selected[1]),
                   SecretStr(selected[2]), http_provider=http_provider)

    def _bind(self, identity):
        if (identity.broker, identity.account_id, identity.raw.get("id")) != (
                "alpaca", self.scope.account_number, self.scope.account_uuid):
            raise BrokerAuthorityRefused("system event source differs from the owned PAPER account")

    async def observe(self, *, identify_account, system_date: date, through: datetime,
                      timeout_seconds: float = 3.0) -> ReadinessObservation:
        from sentinel.execution.activity_stream import events
        import httpx

        if (through.utcoffset() != timedelta(0) or system_date > through.date()
                or not 0 < timeout_seconds <= 10):
            raise ValueError("system observation has an invalid original clock")
        def result(status, reason, signals=()):
            return ReadinessObservation(status=status, reason=reason, signals=signals,
                account_uuid=self.scope.account_uuid, system_date=system_date,
                observed_at=through, qualification_sha256=self.scope.qualification_sha256)
        found, seen = {}, {}
        provider = self._http_provider() if self._http_provider is not None else httpx
        try:
            async with asyncio.timeout(timeout_seconds):
                self._bind(await identify_account())
                async with provider.AsyncClient(timeout=timeout_seconds,
                        auth=(self._key.get_secret_value(), self._secret.get_secret_value()),
                        follow_redirects=False) as client:
                    async with client.stream("GET", ORIGIN + "/v2/events/system",
                            params={"since": system_date.isoformat()},
                            headers={"Accept": "text/event-stream"}) as response:
                        if response.status_code in {401, 403}:
                            return result("UNAVAILABLE", "SOURCE_DENIED")
                        if response.status_code != 200:
                            return result("PENDING", "SOURCE_UNAVAILABLE")
                        count = 0
                        async for raw in events(response.aiter_lines(), malformed=ValueError):
                            count += 1
                            if count > 512:
                                return result("PENDING", "SIGNALS_PENDING")
                            if raw.get("type") not in SIGNALS:
                                continue
                            signal = EodSignal.model_validate(raw)
                            if signal.at > through:
                                return result("UNAVAILABLE", "SOURCE_CONFLICT")
                            old = seen.get(signal.event_id)
                            if old is not None and old != signal:
                                return result("UNAVAILABLE", "SOURCE_CONFLICT")
                            seen[signal.event_id] = signal
                            if signal.system_date == system_date:
                                found[signal.type] = signal
                            if found.keys() == SIGNALS:
                                break
                self._bind(await identify_account())
        except (TimeoutError, OSError, httpx.TransportError, BrokerEvidencePending):
            return result("PENDING", "SOURCE_UNAVAILABLE")
        except ValueError:
            return result("UNAVAILABLE", "SOURCE_CONFLICT")
        ordered = tuple(found[key] for key in sorted(found))
        return result("OBSERVED" if found.keys() == SIGNALS else "PENDING",
                      "SIGNALS_OBSERVED" if found.keys() == SIGNALS else "SIGNALS_PENDING", ordered)
