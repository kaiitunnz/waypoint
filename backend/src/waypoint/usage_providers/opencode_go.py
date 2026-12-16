"""The OpenCode Go subscription usage provider.

``GET https://opencode.ai/inference/go/v1/usage`` with a bearer API key returns
the subscription's rolling (5-hour), weekly and monthly limits. Each configured
entry is one subscription. The usage endpoint carries no account or plan
identity; the key owner's name comes from ``GET /console/api/v2/me`` after a
successful usage read.

The key comes from the captured token source at refresh, is held only for the
request, and is never logged, persisted, or returned.
"""

from datetime import UTC, datetime
from typing import Any

import httpx

from waypoint.schemas import (
    ProviderRateLimitUsage,
    ProviderRefreshResult,
    ProviderUsageSnapshot,
    UsageWindow,
)
from waypoint.usage_providers.base import UsageProviderBase, finite_number

_BASE_URL = "https://opencode.ai"
_USAGE_PATH = "/inference/go/v1/usage"
_ME_PATH = "/console/api/v2/me"
_ACCOUNT_IDENTITY = "opencode-go"

# (API meter, window id, label, length in minutes)
_WINDOWS: tuple[tuple[str, str, str, int | None], ...] = (
    ("rolling", "opencode-go-rolling", "5h", 5 * 60),
    ("weekly", "opencode-go-weekly", "Weekly", 7 * 24 * 60),
    ("monthly", "opencode-go-monthly", "Monthly", None),
)


def _percent(value: Any) -> float | None:
    number = finite_number(value)
    if number is None or number < 0:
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
    try:
        return parsed.astimezone(UTC)
    except OverflowError:
        return None


def _account_name(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    credential = body.get("credential")
    if not isinstance(credential, dict):
        return None
    kind = credential.get("kind")
    if kind == "personal_key":
        user = credential.get("user")
        name = user.get("email") if isinstance(user, dict) else None
    elif kind == "service_key":
        service = credential.get("service_account")
        name = service.get("name") if isinstance(service, dict) else None
    else:
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip()


def _window(
    meter: Any, window_id: str, label: str, minutes: int | None
) -> UsageWindow | None:
    if not isinstance(meter, dict):
        return None
    used_percent = (
        100.0
        if meter.get("status") == "rate-limited"
        else _percent(meter.get("percent"))
    )
    if used_percent is None:
        return None
    return UsageWindow(
        id=window_id,
        label=label,
        used_percent=used_percent,
        window_minutes=minutes,
        resets_at=_reset_time(meter.get("resetsAt")),
    )


class OpenCodeGoUsageProvider(UsageProviderBase):
    type = "opencode_go"
    base_url = _BASE_URL

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # Read once per provider run after a successful usage read; a missing
        # name retries on the next refresh.
        self._account_name: str | None = None

    def load_durable(self) -> None:
        super().load_durable()
        label = self._account_name or self.label
        self._snapshots = {
            key: snapshot.model_copy(update={"account_label": label})
            for key, snapshot in self._snapshots.items()
        }

    def _account_key(self) -> str:
        # A fixed value per entry, never the API key: replacing the key keeps
        # session selections and telemetry history tied to the same account.
        return self._store.account_key_digest(self.id, _ACCOUNT_IDENTITY)

    def _credential_digest(self) -> str:
        # The entry is the credential identity, independent of the key value.
        return self._store.credential_digest(f"{self.type}:{self.id}")

    async def refresh(self, *, force: bool) -> ProviderRefreshResult:
        now = datetime.now(UTC)
        token = self._read_token_env().strip()
        if not token:
            return self._record_failure(now, "missing_token")
        if not self._is_usable_token(token):
            return self._record_failure(now, "identity_failed")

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

        windows = self._parse_windows(resp)
        if not windows:
            return self._record_failure(now, "usage_unavailable")

        snapshot = ProviderUsageSnapshot(
            provider_id=self.id,
            provider_type=self.type,
            account_key=self._account_key(),
            account_label=self._account_name or self.label,
            snapshot=ProviderRateLimitUsage(
                source_id=self.type,
                updated_at=now,
                windows=windows,
            ),
            observed_at=now,
            last_success_at=now,
        )
        credential = self._credential_digest()
        result = self._record_success(snapshot, credential, now)
        if self._account_name is None:
            try:
                name = await self._read_account_name(client, token)
            except Exception:  # noqa: BLE001 - the usage read decides the outcome
                name = None
            if name is not None:
                self._account_name = name
                if name != snapshot.account_label:
                    updated = snapshot.model_copy(update={"account_label": name})
                    self._store.upsert_snapshot(updated, [credential])
                    self.load_durable()
        return result

    async def _read_account_name(
        self, client: httpx.AsyncClient, token: str
    ) -> str | None:
        try:
            resp = await client.get(
                _ME_PATH, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx.HTTPError:
            return None
        if not resp.is_success:
            return None
        try:
            body = resp.json()
        except ValueError:
            return None
        return _account_name(body)

    def _parse_windows(self, resp: httpx.Response) -> list[UsageWindow]:
        try:
            body = resp.json()
        except ValueError:
            return []
        usage = body.get("usage") if isinstance(body, dict) else None
        if not isinstance(usage, dict):
            return []
        windows = [
            _window(usage.get(meter), window_id, label, minutes)
            for meter, window_id, label, minutes in _WINDOWS
        ]
        return [window for window in windows if window is not None]

    def _record_success(
        self, snapshot: ProviderUsageSnapshot, credential: str, now: datetime
    ) -> ProviderRefreshResult:
        self._store.upsert_snapshot(snapshot, [credential])
        self._store.reconcile(self.id, {credential})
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
