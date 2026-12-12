"""The official Lumid usage provider.

All Lumid-specific HTTP, bearer authentication, endpoint paths, and response
parsing live here; nothing outside this module references Lumid. The provider
identifies each configured PAT via ``/api/v1/user`` and publishes that owner's
``/api/v1/me/claude-usage``, whose windows count only the pooled Claude models
the caps limit. Only the admin listing, ``/api/v1/admin/claude-user-usage``,
carries the Opus quota and the last request, so a PAT that can read it adds those
from its owner's row. The row's plain window figures also count unlimited models
such as DeepSeek, so they are never used.

Secrets never leave process memory: PATs are read from the environment at
refresh, held only for the request, and never logged, persisted, or returned.
"""

import asyncio
import logging
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum
from typing import Annotated, Any, NamedTuple

import httpx
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    ValidationError,
    field_validator,
)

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
_USAGE_PATH = "/api/v1/me/claude-usage"
_LISTING_PATH = "/api/v1/admin/claude-user-usage"
_DEFAULT_SHORT_WINDOW = ("4h", 4 * 60)
_WINDOW_LABEL = re.compile(r"(\d{1,4})([hm])")
_SEVEN_DAY_MINUTES = 7 * 24 * 60
_MAX_CONCURRENCY = 4
# Lumid computes its admin listing uncached in 6 to 11 s, so it gets a longer read timeout
# than the other calls, kept under the 30 s at which `waypoint usage --refresh` gives up.
_LISTING_TIMEOUT = 20.0

# Lumid's stand-in for a time it has none: the reset of a window with no usage, the last
# request of an account that made none.
_ZERO_TIME = datetime(1, 1, 1, tzinfo=UTC)
_CAP_LIMIT = 2**63


# ── Lumid response envelopes (extra ignored) ──


class _UserData(BaseModel):
    model_config = ConfigDict(extra="ignore")
    email: str


class _UserEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ret_code: int
    data: _UserData | None = None


def _finite_number(value: Any) -> float | None:
    # A bool is an int to Python, but a JSON true is no number.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _whole_number(value: Any) -> int | None:
    number = _finite_number(value)
    return int(number) if number is not None and number == int(number) else None


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _empty_is_none(value: Any) -> Any:
    # The reset of an idle window is "", not an omitted field.
    return None if value == "" else value


def _drop_zero_time(value: datetime | None) -> datetime | None:
    return None if value == _ZERO_TIME else value


_Number = Annotated[float | None, BeforeValidator(_finite_number)]
_Count = Annotated[int | None, BeforeValidator(_whole_number)]
_Flag = Annotated[bool | None, BeforeValidator(_flag)]
_Time = Annotated[
    datetime | None, BeforeValidator(_empty_is_none), AfterValidator(_drop_zero_time)
]


class _ModelUsage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tokens_7d: _Count = None
    cost_cents_7d: _Number = None


class _UsageData(BaseModel):
    model_config = ConfigDict(extra="ignore")
    five_hour_tokens: int
    seven_day_tokens: int
    five_hour_pct: float
    seven_day_pct: float
    five_hour_reset: _Time = None
    seven_day_reset: _Time = None
    # The ``five_hour_*`` fields describe a window of this length, whatever their name says.
    short_window_label: Any = None
    # An unusable value below reads as None so the limits above survive.
    cap_5h: _Number = None
    cap_7d: _Number = None
    cap_unlimited: _Flag = None
    # Unlike the windows, these three cover every model.
    requests_7d: _Count = None
    cost_cents_7d: _Number = None
    models: dict[str, _ModelUsage] | None = None

    @field_validator("models", mode="before")
    @classmethod
    def _lenient_models(cls, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        return {
            name: entry
            for name, entry in value.items()
            if name and isinstance(entry, dict)
        }


class _UsageEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ret_code: int
    data: _UsageData | None = None


class _ListingRow(BaseModel):
    model_config = ConfigDict(extra="ignore")
    # The zero time for an account that made no request.
    last_ts: _Time = None
    # The listing is cached: the window the row's short-window figures belong to.
    five_hour_reset: _Time = None
    # The same for the 7-day window.
    seven_day_reset: _Time = None
    opus_five_hour_tokens: _Count = None
    opus_seven_day_tokens: _Count = None
    # A limit of 0 means the account has no Opus quota of its own.
    opus_five_hour_limit: _Number = None
    # The same for the 7-day window.
    opus_seven_day_limit: _Number = None


class _ListingData(BaseModel):
    model_config = ConfigDict(extra="ignore")
    users: list[dict[str, Any]] = []


class _ListingEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ret_code: int
    data: _ListingData | None = None


# How reading the admin listing went, worst to best: of one account's snapshots, the
# highest is published.
class _ListingState(IntEnum):
    # Lumid refuses this token the listing (a 4xx, other than a timeout or rate limit).
    REFUSED = 0
    # It could not be read just now: a timeout, network error, 5xx, or an unusable reply.
    UNREADABLE = 1
    # The listing was read, whether or not it lists the account.
    READ = 2


@dataclass
class _Listing:
    state: _ListingState
    # Set only when the listing was read and lists the account.
    row: _ListingRow | None = None


class _Published(NamedTuple):
    # How the listing read went for the credential that read this snapshot.
    listing: _ListingState
    # The snapshot published for the account.
    snapshot: ProviderUsageSnapshot


@dataclass
class _CredResult:
    credential_digest: str
    email: str | None = None
    snapshot: ProviderUsageSnapshot | None = None
    error: ProviderErrorState | None = None
    listing: _ListingState = _ListingState.REFUSED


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
        tokens = self._parse_tokens()
        if not tokens:
            self._status.last_attempt_at = now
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

        account_key = self._store.account_key_digest(self.id, email)
        # The listing is slow, so it is read alongside the usage: a refresh takes the
        # longer of the two, and a failed usage read does not wait for the listing.
        listing_read = asyncio.create_task(self._read_listing(client, headers, email))
        try:
            usage = await self._read_usage(client, headers)
            if isinstance(usage, str):
                return _CredResult(credential_digest, email=email, error=usage)
            listing = await listing_read
        finally:
            listing_read.cancel()
        snapshot = self._build_snapshot(
            email,
            account_key,
            usage,
            listing,
            self._snapshots.get(account_key),
            observed_at,
        )
        return _CredResult(
            credential_digest, email=email, snapshot=snapshot, listing=listing.state
        )

    async def _read_usage(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> _UsageData | ProviderErrorState:
        try:
            resp = await client.get(_USAGE_PATH, headers=headers)
        except httpx.HTTPError:
            return "network"
        if resp.status_code in (401, 403):
            return "permission_denied"
        usage = self._parse_usage(resp)
        return "usage_unavailable" if usage is None else usage

    async def _read_listing(
        self, client: httpx.AsyncClient, headers: dict[str, str], email: str
    ) -> _Listing:
        try:
            resp = await client.get(
                _LISTING_PATH,
                headers=headers,
                timeout=httpx.Timeout(
                    max(self._http_timeout, _LISTING_TIMEOUT),
                    connect=self._http_timeout,
                ),
            )
        except httpx.HTTPError:
            return _Listing(_ListingState.UNREADABLE)
        if 400 <= resp.status_code < 500 and resp.status_code not in (408, 429):
            return _Listing(_ListingState.REFUSED)
        if not resp.is_success:
            return _Listing(_ListingState.UNREADABLE)
        try:
            envelope = _ListingEnvelope.model_validate(resp.json())
            if envelope.ret_code != 0 or envelope.data is None:
                return _Listing(_ListingState.UNREADABLE)
            for entry in envelope.data.users:
                if str(entry.get("email")).strip().lower() == email:
                    return _Listing(
                        _ListingState.READ, _ListingRow.model_validate(entry)
                    )
        except ValueError:
            return _Listing(_ListingState.UNREADABLE)
        return _Listing(_ListingState.READ)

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
        account_key: str,
        usage: _UsageData,
        listing: _Listing,
        previous: ProviderUsageSnapshot | None,
        observed_at: datetime,
    ) -> ProviderUsageSnapshot:
        short_label, short_minutes = _short_window(usage.short_window_label)
        short = _window(
            "lumid-five-hour",
            short_label,
            usage.five_hour_tokens,
            usage.five_hour_pct,
            cap=_usable_cap(usage.cap_5h, usage.cap_unlimited),
            minutes=short_minutes,
            resets_at=usage.five_hour_reset,
        )
        seven = _window(
            "lumid-seven-day",
            "7d",
            usage.seven_day_tokens,
            usage.seven_day_pct,
            cap=_usable_cap(usage.cap_7d, usage.cap_unlimited),
            minutes=_SEVEN_DAY_MINUTES,
            resets_at=usage.seven_day_reset,
        )
        opus, last_ts = _listing_readings(short, seven, listing, previous)
        return ProviderUsageSnapshot(
            provider_id=self.id,
            provider_type=self.type,
            account_key=account_key,
            account_label=email,
            snapshot=ProviderRateLimitUsage(
                source_id=self.type,
                updated_at=observed_at,
                windows=[short, seven, *opus],
            ),
            metadata=ProviderUsageMetadata(
                requests_7d=usage.requests_7d,
                last_ts=last_ts,
                total_cost_7d=_dollars(usage.cost_cents_7d),
                model_breakdown=_model_breakdown(usage.models),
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

        # Merge successful snapshots by account, keeping the one whose admin listing was
        # read best (the first of equals), and track which credentials observed each
        # account for reconciliation.
        best: dict[str, _Published] = {}
        creds_by_account: defaultdict[str, list[str]] = defaultdict(list)
        active_credentials: set[str] = set()

        for res in results:
            active_credentials.add(res.credential_digest)
            if res.snapshot is not None:
                ok_count += 1
                result_counts["success"] = result_counts.get("success", 0) + 1
                key = res.snapshot.account_key
                creds_by_account[key].append(res.credential_digest)
                held = best.get(key)
                if held is None or res.listing > held.listing:
                    best[key] = _Published(res.listing, res.snapshot)
            elif res.error is not None:
                error_counts[res.error] = error_counts.get(res.error, 0) + 1
                errors.append(res.error)

        for key, published in best.items():
            self._store.upsert_snapshot(published.snapshot, creds_by_account[key])
        self._store.reconcile(self.id, active_credentials)
        self.load_durable()

        # Stamped with the counts and snapshots it describes, so a status read while a
        # refresh is in flight shows the previous attempt whole.
        self._status.last_attempt_at = now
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


def _short_window(label: Any) -> tuple[str, int]:
    match = _WINDOW_LABEL.fullmatch(label.strip()) if isinstance(label, str) else None
    if match is None:
        return _DEFAULT_SHORT_WINDOW
    minutes = int(match[1]) * (60 if match[2] == "h" else 1)
    return (match[0], minutes) if minutes > 0 else _DEFAULT_SHORT_WINDOW


def _usable_cap(cap: float | None, unlimited: bool | None = None) -> int | None:
    # A cap below 1 truncates to a zero limit, and one past SQLite's INTEGER range cannot
    # be stored by telemetry.
    if unlimited or cap is None or not 1 <= cap < _CAP_LIMIT:
        return None
    return int(cap)


def _window(
    window_id: str,
    label: str,
    used: int,
    percent: float,
    *,
    cap: int | None,
    minutes: int | None,
    resets_at: datetime | None,
    scope: str | None = None,
) -> UsageWindow:
    return UsageWindow(
        id=window_id,
        label=label,
        used_percent=percent,
        used_tokens=used,
        limit_tokens=cap,
        remaining_tokens=None if cap is None else max(cap - used, 0),
        window_minutes=minutes,
        resets_at=resets_at,
        scope=scope,
    )


def _opus_id(pool: UsageWindow) -> str:
    return f"{pool.id}-opus"


def _opus_window(
    pool: UsageWindow,
    label: str,
    used: int | None,
    limit: float | None,
    row_reset: datetime | None,
) -> UsageWindow | None:
    cap = _usable_cap(limit)
    # Shown only while the account has an Opus limit and has used Opus in the window, and
    # only while the row describes the account's current window: the listing is cached,
    # and Lumid can reset a window early.
    if (
        cap is None
        or used is None
        or used <= 0
        or pool.resets_at is None
        or row_reset != pool.resets_at
    ):
        return None
    return _window(
        _opus_id(pool),
        label,
        used,
        used / cap * 100,
        cap=cap,
        minutes=pool.window_minutes,
        resets_at=pool.resets_at,
        scope="Opus",
    )


def _listing_readings(
    short: UsageWindow,
    seven: UsageWindow,
    listing: _Listing,
    previous: ProviderUsageSnapshot | None,
) -> tuple[list[UsageWindow], datetime | None]:
    if (row := listing.row) is not None:
        opus = [
            _opus_window(
                short,
                f"{short.label} Opus",
                row.opus_five_hour_tokens,
                row.opus_five_hour_limit,
                row.five_hour_reset,
            ),
            _opus_window(
                seven,
                "Weekly Opus",
                row.opus_seven_day_tokens,
                row.opus_seven_day_limit,
                row.seven_day_reset,
            ),
        ]
        return [window for window in opus if window is not None], row.last_ts
    if listing.state is _ListingState.UNREADABLE and previous is not None:
        # A listing that cannot be read just now leaves what it last said, for as long
        # as it describes the account's current window.
        return [
            window
            for pool in (short, seven)
            for window in previous.snapshot.windows
            if window.id == _opus_id(pool)
            and pool.resets_at is not None
            and window.resets_at == pool.resets_at
        ], previous.metadata.last_ts
    return [], None


def _dollars(cents: float | None) -> float | None:
    return None if cents is None else cents / 100


def _model_breakdown(
    models: dict[str, _ModelUsage] | None,
) -> list[ProviderModelUsage] | None:
    if models is None:
        return None
    return [
        ProviderModelUsage(
            model=name, tokens=usage.tokens_7d, cost=_dollars(usage.cost_cents_7d)
        )
        for name, usage in models.items()
    ]
