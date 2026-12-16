"""Lumid usage provider: identity and own usage, the admin listing's Opus quota and last request, error states, multi-PAT, cost, models and caps."""

import asyncio
import json
import os
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from waypoint.schemas import ProviderUsageSnapshot
from waypoint.storage import Storage
from waypoint.usage_providers.lumid import LumidUsageProvider

pytestmark = pytest.mark.asyncio

_EMAIL = "person.name@example.com"

Handler = (
    Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]
)


def _user_ok(email: str = _EMAIL) -> dict[str, Any]:
    return {"ret_code": 0, "message": "ok", "data": {"email": email, "id": "x"}}


def _usage_ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"ret_code": 0, "message": "ok", "data": data}


def _usage(
    five: int = 1_240_000,
    seven: int = 1_350_000,
    five_reset: str = "",
    seven_reset: str = "",
) -> dict[str, Any]:
    # Lumid's own shape: both resets are always present, and "" marks an idle window.
    return {
        "five_hour_tokens": five,
        "seven_day_tokens": seven,
        "five_hour_pct": five / 2_000_000 * 100,
        "seven_day_pct": seven / 20_000_000 * 100,
        "five_hour_reset": five_reset,
        "seven_day_reset": seven_reset,
        "cap_5h": 2_000_000,
        "cap_7d": 20_000_000,
        "cap_unlimited": False,
        "short_window_label": "4h",
        "requests_7d": 355,
    }


def _routes(
    user: dict[str, Any] | int,
    usage: dict[str, Any] | int | str,
    listing: dict[str, Any] | int = 403,
) -> Handler:
    """A MockTransport handler. Int values become that HTTP status with an empty
    body; dicts become 200 with the JSON body and a str is sent as the raw body."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/user":
            if isinstance(user, int):
                return httpx.Response(user, json={"ret_code": 1})
            return httpx.Response(200, json=user)
        if request.url.path == "/api/v1/admin/claude-user-usage":
            if isinstance(listing, int):
                return httpx.Response(listing, json={"ret_code": 1})
            return httpx.Response(200, json=listing)
        if request.url.path == "/api/v1/me/claude-usage":
            if isinstance(usage, int):
                return httpx.Response(usage, json={"ret_code": 1})
            if isinstance(usage, str):
                return httpx.Response(
                    200, content=usage, headers={"content-type": "application/json"}
                )
            return httpx.Response(200, json=usage)
        return httpx.Response(404)

    return handler


def _provider(
    storage: Storage,
    handler: Handler,
    *,
    provider_id: str = "lumid",
) -> LumidUsageProvider:
    return LumidUsageProvider(
        provider_id=provider_id,
        label="Lumid",
        token_env="LUMID_TEST_TOKENS",
        token_source=lambda name: os.environ.get(name, ""),
        store=storage.usage_providers,
        http_timeout=5.0,
        refresh_interval_seconds=300,
        transport=httpx.MockTransport(handler),
    )


def _storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "db.sqlite")


async def test_success_publishes_the_accounts_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(_user_ok(), _usage_ok(_usage())))
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    buckets = provider.buckets()
    assert len(buckets) == 1
    snap = buckets[0]
    assert snap.account_label == _EMAIL
    windows = {w.id: w for w in snap.snapshot.windows}
    assert windows["lumid-five-hour"].used_tokens == 1_240_000
    assert windows["lumid-five-hour"].limit_tokens == 2_000_000
    assert windows["lumid-seven-day"].limit_tokens == 20_000_000
    assert snap.metadata.requests_7d == 355
    await provider.aclose()


@pytest.mark.parametrize("percent", [0.01, 0.5, 1])
async def test_refresh_preserves_low_percentages(
    percent: float, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    data = _usage(five=int(percent * 20_000), seven=int(percent * 200_000))
    provider = _provider(storage, _routes(_user_ok(), _usage_ok(data)))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        windows = provider.buckets()[0].snapshot.windows
        assert [window.used_percent for window in windows] == [percent, percent]
    finally:
        await provider.aclose()


async def test_account_label_is_the_lowercased_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    provider = _provider(
        _storage(tmp_path),
        _routes(_user_ok("PERSON.NAME@EXAMPLE.COM"), _usage_ok(_usage())),
    )
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    assert provider.buckets()[0].account_label == _EMAIL
    await provider.aclose()


_NO_LABEL = object()


@pytest.mark.parametrize(
    ("reported", "label", "minutes"),
    [
        ("4h", "4h", 240),
        ("90m", "90m", 90),
        ("5h", "5h", 300),
        (" 90m ", "90m", 90),
        (_NO_LABEL, "4h", 240),
        ("soon", "4h", 240),
        ("0h", "4h", 240),
        ("1m30s", "4h", 240),
        ("12345h", "4h", 240),
        (4, "4h", 240),
    ],
)
async def test_short_window_takes_the_length_lumid_reports(
    reported: Any,
    label: str,
    minutes: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _usage()
    if reported is _NO_LABEL:
        del data["short_window_label"]
    else:
        data["short_window_label"] = reported
    bucket = await _bucket(tmp_path, monkeypatch, data)
    short, seven = bucket.snapshot.windows
    assert (short.id, short.label, short.window_minutes) == (
        "lumid-five-hour",
        label,
        minutes,
    )
    assert (seven.label, seven.window_minutes) == ("7d", 10_080)


_FIVE_RESET = "2026-07-27T05:00:00Z"
_SEVEN_RESET = "2026-08-01T00:00:00Z"


def _listing(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"ret_code": 0, "message": "ok", "data": {"users": list(rows)}}


def _listing_row(email: str = _EMAIL, **fields: Any) -> dict[str, Any]:
    # The plain figures count unlimited models too, as Lumid's do.
    return {
        "email": email,
        "five_hour_tokens": 1_900_000,
        "seven_day_tokens": 19_000_000,
        "five_hour_pct": 95.0,
        "seven_day_pct": 95.0,
        "opus_five_hour_tokens": 300_000,
        "opus_seven_day_tokens": 400_000,
        "opus_five_hour_limit": 600_000,
        "opus_seven_day_limit": 4_000_000,
        "last_ts": "2026-07-24T12:33:46.107Z",
        # The windows the row's figures belong to: the listing is cached.
        "five_hour_reset": _FIVE_RESET,
        "seven_day_reset": _SEVEN_RESET,
    } | fields


async def _bucket_with_listing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listing: dict[str, Any] | int,
    usage: dict[str, Any] | None = None,
) -> ProviderUsageSnapshot:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    usage = usage or _usage(five_reset=_FIVE_RESET, seven_reset=_SEVEN_RESET)
    provider = _provider(
        _storage(tmp_path), _routes(_user_ok(), _usage_ok(usage), listing)
    )
    try:
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.errors) == (1, [])
        return provider.buckets()[0]
    finally:
        await provider.aclose()


async def test_listing_adds_the_opus_quota_and_last_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _listing_row("other@x.com", opus_five_hour_tokens=9)
    bucket = await _bucket_with_listing(
        tmp_path, monkeypatch, _listing(other, _listing_row("Person.Name@Example.com"))
    )
    short, seven, short_opus, seven_opus = bucket.snapshot.windows
    # The pool's windows keep the account's own figures, not the row's.
    assert (short.used_tokens, seven.used_tokens) == (1_240_000, 1_350_000)
    assert (short_opus.id, short_opus.label) == ("lumid-five-hour-opus", "4h Opus")
    assert (seven_opus.id, seven_opus.label) == ("lumid-seven-day-opus", "Weekly Opus")
    assert (short.scope, seven.scope) == (None, None)
    assert (short_opus.scope, seven_opus.scope) == ("Opus", "Opus")
    assert [
        (w.used_percent, w.used_tokens, w.limit_tokens, w.remaining_tokens)
        for w in (short_opus, seven_opus)
    ] == [(50.0, 300_000, 600_000, 300_000), (10.0, 400_000, 4_000_000, 3_600_000)]
    for opus, pool in ((short_opus, short), (seven_opus, seven)):
        assert opus.window_minutes == pool.window_minutes
        assert opus.resets_at == pool.resets_at is not None
    assert bucket.metadata.last_ts == datetime(
        2026, 7, 24, 12, 33, 46, 107_000, tzinfo=UTC
    )


@pytest.mark.parametrize("listing", [403, 500])
async def test_usage_stands_without_a_readable_listing_row(
    listing: dict[str, Any] | int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket = await _bucket_with_listing(tmp_path, monkeypatch, listing)
    assert [w.label for w in bucket.snapshot.windows] == ["4h", "7d"]
    assert bucket.metadata.last_ts is None
    assert bucket.metadata.requests_7d == 355


@pytest.mark.parametrize(
    ("fields", "labels"),
    [
        ({"opus_five_hour_limit": 0, "opus_seven_day_limit": 0}, []),
        ({"opus_five_hour_limit": None, "opus_seven_day_limit": "big"}, []),
        ({"opus_five_hour_limit": 0}, ["Weekly Opus"]),
        ({"opus_seven_day_tokens": None}, ["4h Opus"]),
        # An Opus window shows only once Opus has been used in it.
        ({"opus_five_hour_tokens": 0}, ["Weekly Opus"]),
        ({"opus_seven_day_tokens": 0}, ["4h Opus"]),
        ({"opus_five_hour_tokens": 0, "opus_seven_day_tokens": 0}, []),
    ],
)
async def test_opus_windows_need_a_limit_and_a_count(
    fields: dict[str, Any],
    labels: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bucket = await _bucket_with_listing(
        tmp_path, monkeypatch, _listing(_listing_row(**fields))
    )
    assert [w.label for w in bucket.snapshot.windows] == ["4h", "7d", *labels]


@pytest.mark.parametrize("last_ts", ["0001-01-01T00:00:00Z", ""])
async def test_a_last_request_with_no_time_is_hidden(
    last_ts: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket = await _bucket_with_listing(
        tmp_path, monkeypatch, _listing(_listing_row(last_ts=last_ts))
    )
    assert bucket.metadata.last_ts is None
    assert len(bucket.snapshot.windows) == 4


@pytest.mark.parametrize(
    ("fields", "labels"),
    [
        ({"five_hour_reset": "2026-07-27T04:00:00Z"}, ["Weekly Opus"]),
        ({"seven_day_reset": "2026-07-31T00:00:00Z"}, ["4h Opus"]),
        # Lumid leaves the reset of an idle window out of a row.
        ({"five_hour_reset": None, "seven_day_reset": None}, []),
        ({"five_hour_reset": "0001-01-01T00:00:00Z"}, ["Weekly Opus"]),
    ],
)
async def test_a_cached_row_from_another_window_shows_no_opus_quota(
    fields: dict[str, Any],
    labels: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = {k: v for k, v in _listing_row(**fields).items() if v is not None}
    bucket = await _bucket_with_listing(tmp_path, monkeypatch, _listing(row))
    assert [w.label for w in bucket.snapshot.windows] == ["4h", "7d", *labels]


async def test_a_row_with_a_reset_shows_no_opus_quota_for_an_idle_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = _usage(five_reset="", seven_reset=_SEVEN_RESET)
    bucket = await _bucket_with_listing(
        tmp_path, monkeypatch, _listing(_listing_row()), usage
    )
    assert [w.label for w in bucket.snapshot.windows] == ["4h", "7d", "Weekly Opus"]


async def test_zero_usage_is_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(
        storage, _routes(_user_ok(), _usage_ok(_usage(five=0, seven=0)))
    )
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    windows = {w.id: w for w in provider.buckets()[0].snapshot.windows}
    assert windows["lumid-five-hour"].used_tokens == 0
    await provider.aclose()


_ABSENT = object()


@pytest.mark.parametrize("window", ["five_hour_reset", "seven_day_reset"])
@pytest.mark.parametrize(
    "no_reset",
    ["", "0001-01-01T00:00:00Z", None, _ABSENT],
    ids=["empty", "zero time", "null", "absent"],
)
async def test_a_window_with_no_reset_keeps_its_reading_and_the_other_its_reset(
    window: str,
    no_reset: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lumid sends "" for the reset of a window with no usage.
    data = _usage(five=0, seven=0, five_reset=_FIVE_RESET, seven_reset=_SEVEN_RESET)
    if no_reset is _ABSENT:
        del data[window]
    else:
        data[window] = no_reset
    short, seven = (await _bucket(tmp_path, monkeypatch, data)).snapshot.windows
    assert (short.used_tokens, seven.used_tokens) == (0, 0)
    assert {"five_hour_reset": short.resets_at, "seven_day_reset": seven.resets_at} == {
        "five_hour_reset": datetime(2026, 7, 27, 5, tzinfo=UTC),
        "seven_day_reset": datetime(2026, 8, 1, tzinfo=UTC),
    } | {window: None}


async def test_an_unreadable_reset_fails_the_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    data = _usage(five_reset="soon")
    provider = _provider(_storage(tmp_path), _routes(_user_ok(), _usage_ok(data)))
    result = await provider.refresh(force=True)
    assert result.errors == ["usage_unavailable"]
    await provider.aclose()


async def test_missing_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LUMID_TEST_TOKENS", raising=False)
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(_user_ok(), _usage_ok(_usage())))
    result = await provider.refresh(force=True)
    assert result.errors == ["missing_token"]
    assert provider.status().error_counts.get("missing_token") == 1
    assert provider.status().last_attempt_at is not None
    await provider.aclose()


@pytest.mark.parametrize(
    "bad_token",
    ["smart\u2019quote", "zero\u200bwidth", "line\nbreak", "lone\udcff"],
    ids=["smart quote", "zero-width space", "newline", "lone surrogate"],
)
async def test_a_non_printable_token_fails_alone(
    bad_token: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", f"tok_a,{bad_token},tok_b")
    seen: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        seen.add(token)
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        return httpx.Response(200, json=_usage_ok(_usage()))

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 2
        assert result.errors == ["identity_failed"]
        assert provider.status().error_counts == {"identity_failed": 1}
        assert seen == {"tok_a", "tok_b"}
    finally:
        await provider.aclose()


async def test_identity_401(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(401, _usage_ok(_usage())))
    result = await provider.refresh(force=True)
    assert "identity_failed" in result.errors
    assert provider.buckets() == []
    await provider.aclose()


async def test_usage_403_is_permission_denied_keeps_last_good(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    good = _provider(storage, _routes(_user_ok(), _usage_ok(_usage())))
    await good.refresh(force=True)
    await good.aclose()
    # A new refresh where usage returns 403 must keep the last-good snapshot.
    denied = _provider(storage, _routes(_user_ok(), 403))
    denied.load_durable()
    result = await denied.refresh(force=True)
    assert "permission_denied" in result.errors
    assert len(denied.buckets()) == 1  # last-good preserved
    await denied.aclose()


async def test_ret_code_error_is_usage_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        return httpx.Response(200, json={"ret_code": 5, "message": "boom"})

    provider = _provider(storage, handler)
    result = await provider.refresh(force=True)
    assert "usage_unavailable" in result.errors
    await provider.aclose()


async def test_malformed_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        return httpx.Response(200, text="not json")

    provider = _provider(storage, handler)
    result = await provider.refresh(force=True)
    assert "usage_unavailable" in result.errors
    await provider.aclose()


async def test_network_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    provider = _provider(storage, handler)
    result = await provider.refresh(force=True)
    assert "network" in result.errors
    await provider.aclose()


async def test_multi_pat_same_owner_deduped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a, tok_b , tok_a")
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(_user_ok(), _usage_ok(_usage())))
    result = await provider.refresh(force=True)
    # tok_a deduped: two distinct tokens, both same owner -> one bucket.
    assert result.ok_count == 2
    assert len(provider.buckets()) == 1
    await provider.aclose()


async def test_multi_pat_distinct_owners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a,tok_b")
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        email = _EMAIL if token == "tok_a" else "second@x.com"
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok(email))
        return httpx.Response(200, json=_usage_ok(_usage()))

    provider = _provider(storage, handler)
    result = await provider.refresh(force=True)
    assert result.ok_count == 2
    labels = {b.account_label for b in provider.buckets()}
    assert labels == {_EMAIL, "second@x.com"}
    await provider.aclose()


async def test_one_pat_fails_other_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "good,bad")
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token == "bad" and request.url.path == "/api/v1/user":
            return httpx.Response(401)
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        return httpx.Response(200, json=_usage_ok(_usage()))

    provider = _provider(storage, handler)
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    assert "identity_failed" in result.errors
    assert len(provider.buckets()) == 1
    await provider.aclose()


async def test_removed_pat_account_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        email = _EMAIL if token == "tok_a" else "second@x.com"
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok(email))
        return httpx.Response(200, json=_usage_ok(_usage()))

    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a,tok_b")
    provider = _provider(storage, handler)
    await provider.refresh(force=True)
    assert len(provider.buckets()) == 2
    # Drop tok_b; second@x.com's account has no remaining configured credential.
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    await provider.refresh(force=True)
    labels = {b.account_label for b in provider.buckets()}
    assert labels == {_EMAIL}
    await provider.aclose()


async def test_no_secret_leak_in_store_or_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "lm_pat_live_SENTINEL_SECRET_9f2c"
    monkeypatch.setenv("LUMID_TEST_TOKENS", sentinel)
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(_user_ok(), _usage_ok(_usage())))
    result = await provider.refresh(force=True)
    account_key = provider.buckets()[0].account_key
    # Not in the refresh result / status.
    assert sentinel not in result.model_dump_json()
    assert sentinel not in json.dumps(provider.status().model_dump(mode="json"))
    await provider.aclose()
    # Not anywhere in the sqlite database bytes, WAL included.
    db_files = sorted(tmp_path.glob("db.sqlite*"))
    assert db_files
    db_bytes = b"".join(path.read_bytes() for path in db_files)
    assert account_key.encode() in db_bytes
    assert sentinel.encode() not in db_bytes
    # Not in the identity key file (it's a random key, but assert regardless).
    key_file = tmp_path / "usage_provider_identity.key"
    assert sentinel.encode() not in key_file.read_bytes()


# Invented values in Lumid's server-source shape; no recording carries them.


def _models() -> dict[str, Any]:
    return {
        "claude-haiku-4-5": {
            "tokens_7d": 19_000_000,
            "weighted_tokens_7d": 1_900_000,
            "cost_cents_7d": 450,
        },
        "claude-opus-4-5": {
            "tokens_7d": 302_000_000,
            "weighted_tokens_7d": 302_000_000,
            "cost_cents_7d": 17_120,
        },
        "claude-pool-model": {
            "tokens_7d": 5_000,
            "weighted_tokens_7d": 5_000,
            "cost_cents_7d": 0,
        },
    }


async def _bucket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]
) -> ProviderUsageSnapshot:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    provider = _provider(_storage(tmp_path), _routes(_user_ok(), _usage_ok(data)))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        return provider.buckets()[0]
    finally:
        await provider.aclose()


async def test_cost_and_models_projected_to_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage() | {"cost_cents_7d": 17_570, "models": _models()}
    metadata = (await _bucket(tmp_path, monkeypatch, data)).metadata
    assert metadata.total_cost_7d == 175.7
    assert metadata.model_breakdown is not None
    assert {m.model: (m.tokens, m.cost) for m in metadata.model_breakdown} == {
        "claude-opus-4-5": (302_000_000, 171.2),
        "claude-haiku-4-5": (19_000_000, 4.5),
        "claude-pool-model": (5_000, 0.0),
    }


async def test_absent_cost_and_models_are_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = (await _bucket(tmp_path, monkeypatch, _usage())).metadata
    assert metadata.total_cost_7d is None
    assert metadata.model_breakdown is None


async def test_empty_models_and_zero_cost_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage() | {"cost_cents_7d": 0, "models": {}}
    metadata = (await _bucket(tmp_path, monkeypatch, data)).metadata
    assert metadata.total_cost_7d == 0.0
    assert metadata.model_breakdown == []


@pytest.mark.parametrize("models", [None, "oops", ["a", "b"], 3])
async def test_unusable_models_do_not_fail_the_read(
    models: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage() | {"cost_cents_7d": "n/a", "models": models}
    bucket = await _bucket(tmp_path, monkeypatch, data)
    assert bucket.metadata.total_cost_7d is None
    assert bucket.metadata.model_breakdown is None
    assert bucket.metadata.requests_7d == 355


async def test_unusable_model_entries_are_dropped_or_blanked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage() | {
        "models": {
            "ok": {"tokens_7d": 5, "cost_cents_7d": 250},
            "bad-figures": {"tokens_7d": "x", "cost_cents_7d": True},
            "not-a-dict": "oops",
            "": {"tokens_7d": 9, "cost_cents_7d": 9},
        }
    }
    metadata = (await _bucket(tmp_path, monkeypatch, data)).metadata
    assert metadata.model_breakdown is not None
    assert [(m.model, m.tokens, m.cost) for m in metadata.model_breakdown] == [
        ("ok", 5, 2.5),
        ("bad-figures", None, None),
    ]


async def test_users_own_caps_set_the_token_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage(five=1_240_000, seven=1_350_000) | {
        "cap_5h": 1_500_000,
        "cap_7d": 15_000_000,
        "cap_unlimited": False,
    }
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, data)).snapshot.windows
    }
    five, seven = windows["lumid-five-hour"], windows["lumid-seven-day"]
    assert (five.limit_tokens, five.remaining_tokens) == (1_500_000, 260_000)
    assert (seven.limit_tokens, seven.remaining_tokens) == (15_000_000, 13_650_000)


async def test_each_window_takes_its_own_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bucket = await _bucket(
        tmp_path, monkeypatch, _usage() | {"cap_5h": 1_500_000, "cap_7d": None}
    )
    short, seven = bucket.snapshot.windows
    assert short.limit_tokens == 1_500_000
    assert (seven.limit_tokens, seven.remaining_tokens) == (None, None)


@pytest.mark.parametrize(
    "caps",
    [
        {"cap_5h": None, "cap_7d": None},
        {"cap_5h": 0, "cap_7d": -1},
        {"cap_5h": "big", "cap_7d": "bigger"},
        {"cap_5h": 10**400, "cap_7d": 1e20},
        {"cap_5h": 0.5, "cap_7d": 2.0**63},
        {"cap_5h": 1_500_000, "cap_7d": 15_000_000, "cap_unlimited": True},
    ],
)
async def test_no_limit_is_shown_without_a_usable_cap(
    caps: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage(five=1_240_000, seven=1_350_000) | caps
    windows = (await _bucket(tmp_path, monkeypatch, data)).snapshot.windows
    assert [(w.limit_tokens, w.remaining_tokens) for w in windows] == [
        (None, None),
        (None, None),
    ]
    assert [w.used_tokens for w in windows] == [1_240_000, 1_350_000]


async def test_caps_at_the_ends_of_the_usable_range_are_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    largest = 2.0**63 - 1024
    data = _usage() | {"cap_5h": 1, "cap_7d": largest}
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, data)).snapshot.windows
    }
    assert windows["lumid-five-hour"].limit_tokens == 1
    assert windows["lumid-seven-day"].limit_tokens == int(largest)


async def test_an_account_read_is_stamped_with_the_attempt_that_read_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    holding = [False]
    forbidden = [False]
    reached = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        if holding[0]:
            reached.set()
            await release.wait()
        if forbidden[0]:
            return httpx.Response(403, json={"ret_code": 1})
        return httpx.Response(200, json=_usage_ok(_usage()))

    provider = _provider(_storage(tmp_path), handler)
    try:
        await provider.refresh(force=True)
        first = provider.status().last_attempt_at
        assert first is not None
        assert provider.buckets()[0].last_success_at == first

        holding[0] = True
        refreshing = asyncio.create_task(provider.refresh(force=True))
        await asyncio.wait_for(reached.wait(), 5)
        # A status read mid-refresh still describes the previous attempt, snapshots and all.
        assert provider.status().last_attempt_at == first
        assert provider.buckets()[0].last_success_at == first
        release.set()
        await refreshing
        second = provider.status().last_attempt_at
        assert second is not None and second > first
        assert provider.buckets()[0].last_success_at == second

        # A refresh that fails is an attempt too: the account keeps its older success.
        holding[0] = False
        forbidden[0] = True
        await provider.refresh(force=True)
        third = provider.status().last_attempt_at
        assert third is not None and third > second
        assert provider.buckets()[0].last_success_at == second
    finally:
        release.set()
        await provider.aclose()


async def test_a_non_boolean_unlimited_flag_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage() | {
        "cap_5h": 1_500_000,
        "cap_7d": 15_000_000,
        "cap_unlimited": "yes",
    }
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, data)).snapshot.windows
    }
    assert windows["lumid-five-hour"].limit_tokens == 1_500_000


async def test_fractional_cents_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _usage() | {
        "cost_cents_7d": 0.4,
        "models": {"tiny": {"tokens_7d": 10, "cost_cents_7d": 0.4}},
    }
    metadata = (await _bucket(tmp_path, monkeypatch, data)).metadata
    assert metadata.total_cost_7d == pytest.approx(0.004)
    assert metadata.model_breakdown is not None
    assert metadata.model_breakdown[0].cost == pytest.approx(0.004)


async def test_non_finite_fractional_and_oversized_figures_are_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    data = _usage() | {
        "cap_5h": "INF",
        "cost_cents_7d": "INF",
        "models": {
            "m": {"tokens_7d": 5.5, "cost_cents_7d": "INF"},
            "huge": {"tokens_7d": 10**400, "cost_cents_7d": 10**400},
        },
    }
    body = json.dumps(_usage_ok(data)).replace('"INF"', "1e999")
    provider = _provider(_storage(tmp_path), _routes(_user_ok(), body))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        bucket = provider.buckets()[0]
    finally:
        await provider.aclose()
    assert bucket.snapshot.windows[0].limit_tokens is None
    assert bucket.metadata.total_cost_7d is None
    assert bucket.metadata.model_breakdown is not None
    assert [(m.tokens, m.cost) for m in bucket.metadata.model_breakdown] == [
        (None, None),
        (None, None),
    ]


class _Lumid:
    """A mutable stand-in for Lumid: set a field, then refresh."""

    def __init__(self) -> None:
        self.usage: dict[str, Any] = _usage(
            five_reset=_FIVE_RESET, seven_reset=_SEVEN_RESET
        )
        self.listing: Any = _listing(_listing_row())

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        if path == "/api/v1/me/claude-usage":
            return httpx.Response(200, json=_usage_ok(self.usage))
        listing = self.listing
        if isinstance(listing, Exception):
            raise listing
        if isinstance(listing, int):
            return httpx.Response(listing, json={"ret_code": 1})
        if isinstance(listing, str):
            return httpx.Response(200, content=listing)
        return httpx.Response(200, json=listing)


def _opus(bucket: ProviderUsageSnapshot) -> list[tuple[str, int | None]]:
    return [(w.label, w.used_tokens) for w in bucket.snapshot.windows[2:]]


_KEPT = [("4h Opus", 300_000), ("Weekly Opus", 400_000)]
_LAST_REQUEST = datetime(2026, 7, 24, 12, 33, 46, 107_000, tzinfo=UTC)


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx.ReadTimeout("slow"), id="timeout"),
        pytest.param(500, id="5xx"),
        pytest.param(408, id="408"),
        pytest.param(429, id="429"),
        pytest.param("not json", id="not json"),
        pytest.param({"ret_code": 5}, id="ret_code on a 200"),
        pytest.param({"ret_code": 0, "data": None}, id="no data"),
        pytest.param({"ret_code": 0, "data": {"users": "oops"}}, id="bad users"),
        pytest.param(_listing(_listing_row(last_ts="soon")), id="bad row"),
    ],
)
async def test_a_listing_that_fails_for_a_passing_reason_keeps_its_last_reading(
    failure: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    lumid = _Lumid()
    provider = _provider(_storage(tmp_path), lumid)
    try:
        await provider.refresh(force=True)
        assert _opus(provider.buckets()[0]) == _KEPT
        lumid.usage |= {"five_hour_tokens": 1_300_000}
        lumid.listing = failure
        result = await provider.refresh(force=True)
        # The failed read neither fails the refresh nor stalls the usage it carries.
        assert (result.ok_count, result.errors) == (1, [])
        bucket = provider.buckets()[0]
        assert bucket.snapshot.windows[0].used_tokens == 1_300_000
        assert _opus(bucket) == _KEPT
        assert bucket.metadata.last_ts == _LAST_REQUEST
    finally:
        await provider.aclose()


async def test_the_kept_reading_survives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    lumid = _Lumid()
    first = _provider(_storage(tmp_path), lumid)
    await first.refresh(force=True)
    await first.aclose()
    lumid.listing = httpx.ReadTimeout("slow")
    second = _provider(_storage(tmp_path), lumid)
    second.load_durable()
    try:
        await second.refresh(force=True)
        assert _opus(second.buckets()[0]) == _KEPT
        assert second.buckets()[0].metadata.last_ts == _LAST_REQUEST
    finally:
        await second.aclose()


@pytest.mark.parametrize(
    ("usage", "kept"),
    [
        pytest.param(
            {"five_hour_reset": "2026-07-27T09:00:00Z"},
            [("Weekly Opus", 400_000)],
            id="short window renewed",
        ),
        pytest.param(
            {"five_hour_reset": ""},
            [("Weekly Opus", 400_000)],
            id="short window idle",
        ),
        pytest.param(
            {"seven_day_reset": "2026-08-08T00:00:00Z"},
            [("4h Opus", 300_000)],
            id="7-day window renewed",
        ),
        pytest.param(
            {"seven_day_reset": ""}, [("4h Opus", 300_000)], id="7-day window idle"
        ),
        pytest.param(
            {"five_hour_reset": "", "seven_day_reset": ""}, [], id="both idle"
        ),
    ],
)
async def test_a_kept_window_is_dropped_once_its_lumid_window_has_ended(
    usage: dict[str, Any],
    kept: list[tuple[str, int]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    lumid = _Lumid()
    provider = _provider(_storage(tmp_path), lumid)
    try:
        await provider.refresh(force=True)
        # Past a reset the account's window is a new one, or idle; an early reset by
        # Lumid looks the same.
        lumid.listing = httpx.ReadTimeout("slow")
        lumid.usage |= usage
        await provider.refresh(force=True)
        bucket = provider.buckets()[0]
        assert _opus(bucket) == kept
        # The last request is a fact about the past, not about a window.
        assert bucket.metadata.last_ts == _LAST_REQUEST
    finally:
        await provider.aclose()


@pytest.mark.parametrize("refusal", [401, 403, 404])
async def test_a_refused_listing_clears_the_opus_quota_and_last_request(
    refusal: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    lumid = _Lumid()
    provider = _provider(_storage(tmp_path), lumid)
    try:
        await provider.refresh(force=True)
        lumid.listing = refusal
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.errors) == (1, [])
        bucket = provider.buckets()[0]
        assert _opus(bucket) == []
        assert bucket.metadata.last_ts is None
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    ("listing", "last_request"),
    [
        (_listing(), None),
        (_listing(_listing_row("other@x.com")), None),
        # The row is read and says the account has no Opus limit; its last request stands.
        (
            _listing(_listing_row(opus_five_hour_limit=0, opus_seven_day_limit=0)),
            _LAST_REQUEST,
        ),
    ],
    ids=["empty", "someone else", "no Opus limit"],
)
async def test_a_listing_that_reads_well_without_the_opus_quota_clears_it(
    listing: dict[str, Any],
    last_request: datetime | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    lumid = _Lumid()
    provider = _provider(_storage(tmp_path), lumid)
    try:
        await provider.refresh(force=True)
        lumid.listing = listing
        await provider.refresh(force=True)
        bucket = provider.buckets()[0]
        assert _opus(bucket) == []
        assert bucket.metadata.last_ts == last_request
    finally:
        await provider.aclose()


async def test_the_two_reads_run_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    in_flight = {"usage": asyncio.Event(), "listing": asyncio.Event()}
    lumid = _Lumid()

    async def handler(request: httpx.Request) -> httpx.Response:
        name = {
            "/api/v1/me/claude-usage": "usage",
            "/api/v1/admin/claude-user-usage": "listing",
        }.get(request.url.path)
        if name is not None:
            # Each read waits for the other to be in flight, so one that starts only after
            # the other has finished never completes.
            in_flight[name].set()
            other = in_flight["listing" if name == "usage" else "usage"]
            await asyncio.wait_for(other.wait(), 5)
        return lumid(request)

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.errors) == (1, [])
        assert _opus(provider.buckets()[0]) == _KEPT
    finally:
        await provider.aclose()


def _plain_token_is_refused(lumid: _Lumid) -> Handler:
    """Lumid, except that the token `tok_plain` may not read the admin listing."""

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if request.url.path.endswith("claude-user-usage") and token == "tok_plain":
            return httpx.Response(403, json={"ret_code": 1})
        return lumid(request)

    return handler


@pytest.mark.parametrize("tokens", ["tok_plain,tok_admin", "tok_admin,tok_plain"])
async def test_two_tokens_of_one_account_publish_the_one_whose_listing_was_read(
    tokens: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", tokens)
    lumid = _Lumid()
    provider = _provider(_storage(tmp_path), _plain_token_is_refused(lumid))
    try:
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.errors) == (2, [])
        (bucket,) = provider.buckets()
        assert _opus(bucket) == _KEPT
        assert bucket.metadata.last_ts == _LAST_REQUEST
    finally:
        await provider.aclose()


@pytest.mark.parametrize("tokens", ["tok_plain,tok_admin", "tok_admin,tok_plain"])
async def test_an_unreadable_listing_beats_a_refused_one_between_two_tokens(
    tokens: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", tokens)
    lumid = _Lumid()
    provider = _provider(_storage(tmp_path), _plain_token_is_refused(lumid))
    try:
        await provider.refresh(force=True)
        assert _opus(provider.buckets()[0]) == _KEPT
        lumid.listing = httpx.ReadTimeout("slow")
        await provider.refresh(force=True)
        (bucket,) = provider.buckets()
        assert _opus(bucket) == _KEPT
        assert bucket.metadata.last_ts == _LAST_REQUEST
    finally:
        await provider.aclose()


async def test_a_failed_usage_read_does_not_wait_for_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    never = asyncio.Event()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/user":
            return httpx.Response(200, json=_user_ok())
        if request.url.path == "/api/v1/me/claude-usage":
            await asyncio.wait_for(started.wait(), 5)
            return httpx.Response(500)
        started.set()
        try:
            await never.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return httpx.Response(403)

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await asyncio.wait_for(provider.refresh(force=True), 5)
        assert result.errors == ["usage_unavailable"]
        await asyncio.wait_for(cancelled.wait(), 5)
    finally:
        await provider.aclose()


async def test_the_slow_listing_gets_a_longer_read_timeout_than_the_other_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    lumid = _Lumid()
    reads: dict[str, float] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        reads[request.url.path] = request.extensions["timeout"]["read"]
        return lumid(request)

    provider = _provider(_storage(tmp_path), handler)
    try:
        await provider.refresh(force=True)
    finally:
        await provider.aclose()
    assert reads == {
        "/api/v1/user": 5.0,
        "/api/v1/me/claude-usage": 5.0,
        "/api/v1/admin/claude-user-usage": 20.0,
    }
