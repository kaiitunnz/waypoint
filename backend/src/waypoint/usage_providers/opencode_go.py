"""The OpenCode Go subscription usage provider.

``GET https://opencode.ai/inference/go/v1/usage`` with a bearer API key returns
the subscription's rolling (5-hour), weekly and monthly limits as whole-number
percentages with reset times. Each configured entry is one subscription: the
API carries no account or plan identity, and a key cannot be told apart from
another.

Secrets never leave process memory: the key comes from the captured token
source at refresh, is held only for the request, and is never logged,
persisted, or returned.
"""

import math
from datetime import UTC, datetime
from typing import Any

import httpx

from waypoint.schemas import (
    ProviderRateLimitUsage,
    ProviderRefreshResult,
    ProviderUsageSnapshot,
    UsageWindow,
)
from waypoint.usage_providers.base import UsageProviderBase

_BASE_URL = "https://opencode.ai"
_USAGE_PATH = "/inference/go/v1/usage"
_ACCOUNT_IDENTITY = "opencode-go"

# (API meter, window id, label, length in minutes)
_WINDOWS: tuple[tuple[str, str, str, int | None], ...] = (
    ("rolling", "opencode-go-rolling", "5h", 5 * 60),
    ("weekly", "opencode-go-weekly", "Weekly", 7 * 24 * 60),
    ("monthly", "opencode-go-monthly", "Monthly", None),
)


def _percent(value: Any) -> float | None:
    # A bool is an int to Python, but a JSON true is no percentage.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return min(number, 100.0)


def _reset_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _window(
    meter: Any, window_id: str, label: str, minutes: int | None
) -> UsageWindow | None:
    if not isinstance(meter, dict):
        return None
    percent = _percent(meter.get("percent"))
    if percent is None:
        return None
    return UsageWindow(
        id=window_id,
        label=label,
        # ``rate-limited`` means the limit is used up, whatever percent says.
        used_percent=100.0 if meter.get("status") == "rate-limited" else percent,
        window_minutes=minutes,
        resets_at=_reset_time(meter.get("resetsAt")),
    )


class OpenCodeGoUsageProvider(UsageProviderBase):
    type = "opencode_go"
    base_url = _BASE_URL

    def _account_key(self) -> str:
        # A fixed value per entry, never the API key: replacing the key keeps
        # session selections and telemetry history tied to the same account.
        return self._store.account_key_digest(self.id, _ACCOUNT_IDENTITY)

    def _credential_digest(self) -> str:
        # One key per entry, and the entry is the credential identity, so a key
        # replacement keeps its last-good snapshot through reconciliation.
        return self._store.credential_digest(f"{self.type}:{self.id}")

    async def refresh(self, *, force: bool) -> ProviderRefreshResult:
        now = datetime.now(UTC)
        token = self._read_token_env().strip()
        if not token:
            return self._record_failure(now, "missing_token")

        client = await self._get_client()
        try:
            resp = await client.get(
                _USAGE_PATH, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError:
            return self._record_failure(now, "network")
        if resp.status_code == 401:
            return self._record_failure(now, "identity_failed")
        if resp.status_code == 403:
            return self._record_failure(now, "permission_denied")
        if not resp.is_success:
            return self._record_failure(now, "usage_unavailable")

        usage = self._parse_usage(resp)
        windows = [] if usage is None else self._windows(usage)
        if not windows:
            return self._record_failure(now, "usage_unavailable")

        snapshot = ProviderUsageSnapshot(
            provider_id=self.id,
            provider_type=self.type,
            account_key=self._account_key(),
            account_label=self.label,
            snapshot=ProviderRateLimitUsage(
                source_id=self.type,
                updated_at=now,
                windows=windows,
            ),
            observed_at=now,
            last_success_at=now,
        )
        return self._record_success(snapshot, [self._credential_digest()], now)

    def _parse_usage(self, resp: httpx.Response) -> dict[str, Any] | None:
        try:
            body = resp.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None
        usage = body.get("usage")
        return usage if isinstance(usage, dict) else None

    def _record_success(
        self,
        snapshot: ProviderUsageSnapshot,
        credentials: list[str],
        now: datetime,
    ) -> ProviderRefreshResult:
        self._store.upsert_snapshot(snapshot, credentials)
        self._store.reconcile(self.id, set(credentials))
        self.load_durable()
        self._status.last_attempt_at = now
        self._status.result_counts = {"success": 1}
        self._status.error_counts = {}
        self._status.last_success_at = now
        return ProviderRefreshResult(
            provider_id=self.id,
            ok_count=1,
            last_attempt_at=now,
            last_success_at=now,
        )

    def _windows(self, usage: dict[str, Any]) -> list[UsageWindow]:
        windows = [
            _window(usage.get(meter), window_id, label, minutes)
            for meter, window_id, label, minutes in _WINDOWS
        ]
        return [window for window in windows if window is not None]
