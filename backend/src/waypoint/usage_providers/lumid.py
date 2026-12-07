"""The official Lumid usage provider.

All Lumid-specific HTTP, bearer authentication, endpoint paths, and response
parsing live here; nothing outside this module references Lumid. The provider
identifies each configured PAT via ``/api/v1/user`` and publishes only that
owner's matching ``/api/v1/admin/claude-user-usage`` row.

Secrets never leave process memory: PATs are read from the environment at
refresh, held only for the request, and never logged, persisted, or returned.
"""

import asyncio
import logging
import math
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from waypoint.schemas import (
    ProviderErrorState,
    ProviderModelUsage,
    ProviderRateLimitUsage,
    ProviderRefreshResult,
    ProviderUsageMetadata,
    ProviderUsageSnapshot,
    ProviderUsageStatus,
    UsageWindow,
)
from waypoint.usage_providers.store import UsageProviderStore

log = logging.getLogger(__name__)

_BASE_URL = "https://lum.id"
_USER_PATH = "/api/v1/user"
_USAGE_PATH = "/api/v1/admin/claude-user-usage"
_FIVE_HOUR_MINUTES = 300
_SEVEN_DAY_MINUTES = 7 * 24 * 60
_MAX_CONCURRENCY = 4

# Lumid sends this UTC instant for a window with no usage (no reset available).
_NO_RESET_SENTINEL = datetime(1, 1, 1, tzinfo=UTC)


# ── Lumid response envelopes (extra ignored) ──


class _UserData(BaseModel):
    model_config = ConfigDict(extra="ignore")
    email: str


class _UserEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ret_code: int
    data: _UserData | None = None


def _finite_number(value: Any) -> float | None:
    """A JSON number as a float; anything else (a string, a bool, NaN) is None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _whole_number(value: Any) -> int | None:
    number = _finite_number(value)
    return int(number) if number is not None and number == int(number) else None


class _ModelUsage(BaseModel):
    """One model's 7-day usage in a row's ``models`` map."""

    model_config = ConfigDict(extra="ignore")
    tokens_7d: int | None = None
    cost_cents_7d: float | None = None


class _UsageRow(BaseModel):
    """One user's row of ``claude-user-usage``.

    The optional fields below the resets are Lumid's per-user caps, 7-day cost
    (cents) and per-model usage. They are shaped after Lumid's server source
    (``lumid-identity`` ``admin_claude_quota.go``), not a recorded response, and a
    deployment that lacks or garbles them must still yield the limits above, so
    they are read leniently and an unusable value becomes ``None``.
    """

    model_config = ConfigDict(extra="ignore")
    email: str
    five_hour_tokens: int
    seven_day_tokens: int
    five_hour_pct: float
    seven_day_pct: float
    requests_7d: int | None = None
    last_ts: datetime | None = None
    five_hour_reset: datetime | None = None
    seven_day_reset: datetime | None = None
    cap_5h: float | None = None
    cap_7d: float | None = None
    cap_unlimited: bool | None = None
    cost_cents_7d: float | None = None
    models: dict[str, _ModelUsage] | None = None

    @field_validator("cap_5h", "cap_7d", "cost_cents_7d", mode="before")
    @classmethod
    def _lenient_number(cls, value: Any) -> float | None:
        return _finite_number(value)

    @field_validator("cap_unlimited", mode="before")
    @classmethod
    def _lenient_flag(cls, value: Any) -> bool | None:
        return value if isinstance(value, bool) else None

    @field_validator("models", mode="before")
    @classmethod
    def _lenient_models(cls, value: Any) -> dict[str, _ModelUsage] | None:
        if not isinstance(value, dict):
            return None
        return {
            name: _ModelUsage(
                tokens_7d=_whole_number(entry.get("tokens_7d")),
                cost_cents_7d=_finite_number(entry.get("cost_cents_7d")),
            )
            for name, entry in value.items()
            if isinstance(name, str) and name and isinstance(entry, dict)
        }

    @field_validator("five_hour_reset", "seven_day_reset")
    @classmethod
    def _drop_no_reset_sentinel(cls, value: datetime | None) -> datetime | None:
        return None if value == _NO_RESET_SENTINEL else value


class _UsageData(BaseModel):
    model_config = ConfigDict(extra="ignore")
    five_hour_tokens: int  # common cap
    seven_day_tokens: int  # common cap
    users: list[_UsageRow] = []


class _UsageEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ret_code: int
    data: _UsageData | None = None


@dataclass
class _CredResult:
    credential_digest: str
    email: str | None = None
    snapshot: ProviderUsageSnapshot | None = None
    error: ProviderErrorState | None = None


@dataclass
class _Status:
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    result_counts: dict[str, int] = field(default_factory=dict)
    error_counts: dict[str, int] = field(default_factory=dict)


class LumidUsageProvider:
    type = "lumid"

    def __init__(
        self,
        *,
        provider_id: str,
        label: str,
        token_env: str,
        store: UsageProviderStore,
        http_timeout: float,
        refresh_interval_seconds: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.id = provider_id
        self.label = label
        self._token_env = token_env
        self._store = store
        self._http_timeout = http_timeout
        self.refresh_interval_seconds = refresh_interval_seconds
        self._transport = transport
        self._snapshots: dict[str, ProviderUsageSnapshot] = {}
        self._status = _Status()
        self._client: httpx.AsyncClient | None = None

    def load_durable(self) -> None:
        self._snapshots = {
            snap.account_key: snap for snap in self._store.load_snapshots(self.id)
        }

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=_BASE_URL,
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

    def _parse_tokens(self) -> list[str]:
        raw = os.environ.get(self._token_env, "")
        seen: set[str] = set()
        tokens: list[str] = []
        for part in raw.split(","):
            token = part.strip()
            if token and token not in seen:
                seen.add(token)
                tokens.append(token)
        return tokens

    async def refresh(self, *, force: bool) -> ProviderRefreshResult:
        now = datetime.now(UTC)
        self._status.last_attempt_at = now
        tokens = self._parse_tokens()
        if not tokens:
            self._status.result_counts = {"missing_token": 1}
            self._status.error_counts = {"missing_token": 1}
            return ProviderRefreshResult(
                provider_id=self.id,
                error_count=1,
                last_attempt_at=now,
                last_success_at=self._status.last_success_at,
                errors=["missing_token"],
            )

        semaphore = asyncio.Semaphore(_MAX_CONCURRENCY)

        async def guarded(token: str) -> _CredResult:
            async with semaphore:
                return await self._fetch_one(token, now)

        results = await asyncio.gather(*(guarded(token) for token in tokens))
        return self._reconcile_and_summarize(results, now)

    async def _fetch_one(self, token: str, observed_at: datetime) -> _CredResult:
        credential_digest = self._store.credential_digest(token)
        client = await self._get_client()
        headers = {"Authorization": f"Bearer {token}"}

        try:
            user_resp = await client.get(_USER_PATH, headers=headers)
        except httpx.HTTPError:
            return _CredResult(credential_digest, error="network")
        if user_resp.status_code in (401, 403):
            return _CredResult(credential_digest, error="identity_failed")
        email = self._parse_email(user_resp)
        if email is None:
            return _CredResult(credential_digest, error="identity_failed")

        try:
            usage_resp = await client.get(_USAGE_PATH, headers=headers)
        except httpx.HTTPError:
            return _CredResult(credential_digest, email=email, error="network")
        if usage_resp.status_code in (401, 403):
            return _CredResult(
                credential_digest, email=email, error="permission_denied"
            )
        usage_data = self._parse_usage(usage_resp)
        if usage_data is None:
            return _CredResult(
                credential_digest, email=email, error="usage_unavailable"
            )

        row = _select_row(usage_data.users, email)
        if row is None:
            return _CredResult(
                credential_digest, email=email, error="no_matching_usage"
            )

        snapshot = self._build_snapshot(email, row, usage_data, observed_at)
        return _CredResult(credential_digest, email=email, snapshot=snapshot)

    def _parse_email(self, resp: httpx.Response) -> str | None:
        try:
            envelope = _UserEnvelope.model_validate(resp.json())
        except (ValueError, ValidationError):
            return None
        if envelope.ret_code != 0 or envelope.data is None:
            return None
        email = envelope.data.email.strip().lower()
        return email or None

    def _parse_usage(self, resp: httpx.Response) -> _UsageData | None:
        try:
            envelope = _UsageEnvelope.model_validate(resp.json())
        except (ValueError, ValidationError):
            return None
        if envelope.ret_code != 0 or envelope.data is None:
            return None
        return envelope.data

    def _build_snapshot(
        self,
        email: str,
        row: _UsageRow,
        usage: _UsageData,
        observed_at: datetime,
    ) -> ProviderUsageSnapshot:
        five_cap = _user_cap(row, row.cap_5h, usage.five_hour_tokens)
        seven_cap = _user_cap(row, row.cap_7d, usage.seven_day_tokens)
        windows = [
            UsageWindow(
                id="lumid-five-hour",
                label="5h",
                used_percent=row.five_hour_pct,
                used_tokens=row.five_hour_tokens,
                limit_tokens=five_cap,
                remaining_tokens=max(five_cap - row.five_hour_tokens, 0),
                window_minutes=_FIVE_HOUR_MINUTES,
                resets_at=row.five_hour_reset,
            ),
            UsageWindow(
                id="lumid-seven-day",
                label="7d",
                used_percent=row.seven_day_pct,
                used_tokens=row.seven_day_tokens,
                limit_tokens=seven_cap,
                remaining_tokens=max(seven_cap - row.seven_day_tokens, 0),
                window_minutes=_SEVEN_DAY_MINUTES,
                resets_at=row.seven_day_reset,
            ),
        ]
        account_key = self._store.account_key_digest(self.id, email)
        return ProviderUsageSnapshot(
            provider_id=self.id,
            provider_type=self.type,
            account_key=account_key,
            account_label=email,
            snapshot=ProviderRateLimitUsage(
                source_id=self.type,
                updated_at=observed_at,
                windows=windows,
            ),
            metadata=ProviderUsageMetadata(
                requests_7d=row.requests_7d,
                last_ts=row.last_ts,
                total_cost_7d=_dollars(row.cost_cents_7d),
                model_breakdown=_model_breakdown(row.models),
            ),
            observed_at=observed_at,
            last_success_at=observed_at,
        )

    def _reconcile_and_summarize(
        self, results: list[_CredResult], now: datetime
    ) -> ProviderRefreshResult:
        result_counts: dict[str, int] = {}
        error_counts: dict[str, int] = {}
        errors: list[ProviderErrorState] = []
        ok_count = 0

        # Merge successful snapshots by account, keeping the freshest, and track
        # which credentials observed each account for reconciliation.
        fresh: dict[str, ProviderUsageSnapshot] = {}
        creds_by_account: dict[str, list[str]] = {}
        active_credentials: set[str] = set()

        for res in results:
            active_credentials.add(res.credential_digest)
            if res.snapshot is not None:
                ok_count += 1
                result_counts["success"] = result_counts.get("success", 0) + 1
                key = res.snapshot.account_key
                creds_by_account.setdefault(key, []).append(res.credential_digest)
                existing = fresh.get(key)
                if existing is None or res.snapshot.observed_at > existing.observed_at:
                    fresh[key] = res.snapshot
            elif res.error is not None:
                error_counts[res.error] = error_counts.get(res.error, 0) + 1
                errors.append(res.error)

        for key, snapshot in fresh.items():
            self._store.upsert_snapshot(snapshot, creds_by_account[key])
        self._store.reconcile(self.id, active_credentials)
        self.load_durable()

        self._status.result_counts = result_counts | error_counts
        self._status.error_counts = error_counts
        if ok_count:
            self._status.last_success_at = now

        return ProviderRefreshResult(
            provider_id=self.id,
            ok_count=ok_count,
            error_count=len(errors),
            last_attempt_at=now,
            last_success_at=self._status.last_success_at,
            errors=errors,
        )


def _select_row(rows: list[_UsageRow], email: str) -> _UsageRow | None:
    for row in rows:
        if row.email.strip().lower() == email:
            return row
    return None


def _user_cap(row: _UsageRow, cap: float | None, common: int) -> int:
    """The cap the row's percentages divide by: the user's own, else the common one.

    An uncapped user carries no meaningful cap, so the common one stands in.
    """
    if row.cap_unlimited or cap is None or cap <= 0:
        return common
    return int(cap)


def _dollars(cents: float | None) -> float | None:
    return None if cents is None else round(cents / 100, 2)


def _model_breakdown(
    models: dict[str, _ModelUsage] | None,
) -> list[ProviderModelUsage] | None:
    """The row's per-model usage, costliest first; None when the row has no ``models``."""
    if models is None:
        return None
    breakdown = [
        ProviderModelUsage(
            model=name, tokens=usage.tokens_7d, cost=_dollars(usage.cost_cents_7d)
        )
        for name, usage in models.items()
    ]
    breakdown.sort(
        key=lambda item: (-(item.cost or 0), -(item.tokens or 0), item.model)
    )
    return breakdown
