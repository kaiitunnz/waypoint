"""Shared lifecycle, status bookkeeping and snapshot loading for usage providers."""

import math
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from waypoint.schemas import (
    ProviderErrorState,
    ProviderRefreshResult,
    ProviderUsageSnapshot,
    ProviderUsageStatus,
)
from waypoint.usage_providers.store import UsageProviderStore

# Resolves an environment variable name to its captured value (or "" when unset).
TokenSource = Callable[[str], str]


def finite_number(value: Any) -> float | None:
    """A finite JSON number as a float; booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


@dataclass
class ProviderStatusState:
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    result_counts: dict[str, int] = field(default_factory=dict)
    error_counts: dict[str, int] = field(default_factory=dict)


class UsageProviderBase(ABC):
    type: str
    base_url: str

    def __init__(
        self,
        *,
        provider_id: str,
        label: str,
        token_env: str,
        token_source: TokenSource,
        store: UsageProviderStore,
        http_timeout: float,
        refresh_interval_seconds: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.id = provider_id
        self.label = label
        self._token_env = token_env
        self._token_source = token_source
        self._store = store
        self._http_timeout = http_timeout
        self.refresh_interval_seconds = refresh_interval_seconds
        self._transport = transport
        self._snapshots: dict[str, ProviderUsageSnapshot] = {}
        self._status = ProviderStatusState()
        self._client: httpx.AsyncClient | None = None

    def load_durable(self) -> None:
        self._snapshots = {
            snap.account_key: snap
            for snap in self._store.load_snapshots(self.id)
            if snap.provider_type == self.type
        }

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self._http_timeout,
                follow_redirects=False,
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def buckets(self) -> list[ProviderUsageSnapshot]:
        return list(self._snapshots.values())

    def status(self) -> ProviderUsageStatus:
        return ProviderUsageStatus(
            provider_id=self.id,
            provider_type=self.type,
            provider_label=self.label,
            enabled=True,
            last_attempt_at=self._status.last_attempt_at,
            last_success_at=self._status.last_success_at,
            stale=self._is_stale(),
            result_counts=dict(self._status.result_counts),
            error_counts=dict(self._status.error_counts),
        )

    def _is_stale(self) -> bool:
        if self._status.last_success_at is None:
            return bool(self._snapshots)
        threshold = max(2 * self.refresh_interval_seconds, 600)
        age = (datetime.now(UTC) - self._status.last_success_at).total_seconds()
        return age > threshold

    @abstractmethod
    async def refresh(self, *, force: bool) -> ProviderRefreshResult:
        """Fetch fresh usage and record the attempt."""

    @staticmethod
    def _is_usable_token(token: str) -> bool:
        return bool(token) and token.isascii() and token.isprintable()

    def _read_token_env(self) -> str:
        return self._token_source(self._token_env)

    def _record_failure(
        self, now: datetime, error: ProviderErrorState
    ) -> ProviderRefreshResult:
        # Stamped with the counts it describes, so a status read while a
        # refresh is in flight shows the previous attempt whole.
        self._status.last_attempt_at = now
        self._status.result_counts = {error: 1}
        self._status.error_counts = {error: 1}
        return ProviderRefreshResult(
            provider_id=self.id,
            error_count=1,
            last_attempt_at=now,
            last_success_at=self._status.last_success_at,
            errors=[error],
        )
