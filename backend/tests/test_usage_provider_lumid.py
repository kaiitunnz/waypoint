"""Lumid usage provider: identity+usage selection, error states, multi-PAT, cost, models and caps."""

import asyncio
import json
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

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


def _usage_ok(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "ret_code": 0,
        "message": "ok",
        "data": {
            "five_hour_tokens": 2_000_000,
            "seven_day_tokens": 20_000_000,
            "users": rows,
        },
    }


def _row(
    email: str = _EMAIL,
    five: int = 1_240_000,
    seven: int = 1_350_000,
    five_reset: str | None = None,
    seven_reset: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "email": email,
        "five_hour_tokens": five,
        "seven_day_tokens": seven,
        "five_hour_pct": five / 2_000_000 * 100,
        "seven_day_pct": seven / 20_000_000 * 100,
        "requests_7d": 355,
        "last_ts": "2026-07-24T12:33:46.107Z",
    }
    if five_reset is not None:
        row["five_hour_reset"] = five_reset
    if seven_reset is not None:
        row["seven_day_reset"] = seven_reset
    return row


def _routes(
    user: dict[str, Any] | int,
    usage: dict[str, Any] | int | str,
) -> Handler:
    """A MockTransport handler. Int values become that HTTP status with an empty
    body; dicts become 200 with the JSON body and a str is sent as the raw body."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/user":
            if isinstance(user, int):
                return httpx.Response(user, json={"ret_code": 1})
            return httpx.Response(200, json=user)
        if request.url.path == "/api/v1/admin/claude-user-usage":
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
        store=storage.usage_providers,
        http_timeout=5.0,
        refresh_interval_seconds=300,
        transport=httpx.MockTransport(handler),
    )


def _storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "db.sqlite")


async def test_success_selects_matching_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([_row()])))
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
    row = _row(five=int(percent * 20_000), seven=int(percent * 200_000))
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([row])))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        windows = provider.buckets()[0].snapshot.windows
        assert [window.used_percent for window in windows] == [percent, percent]
    finally:
        await provider.aclose()


async def test_case_insensitive_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(
        storage,
        _routes(_user_ok("PERSON.NAME@EXAMPLE.COM"), _usage_ok([_row(email=_EMAIL)])),
    )
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    assert provider.buckets()[0].account_label == _EMAIL
    await provider.aclose()


async def test_only_matching_row_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    rows = [
        _row(email="other@x.com", five=9),
        _row(),
        _row(email="third@x.com", five=7),
    ]
    provider = _provider(storage, _routes(_user_ok(), _usage_ok(rows)))
    await provider.refresh(force=True)
    buckets = provider.buckets()
    assert len(buckets) == 1
    assert buckets[0].account_label == _EMAIL
    await provider.aclose()


async def test_zero_usage_row_is_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(
        storage, _routes(_user_ok(), _usage_ok([_row(five=0, seven=0)]))
    )
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    windows = {w.id: w for w in provider.buckets()[0].snapshot.windows}
    assert windows["lumid-five-hour"].used_tokens == 0
    await provider.aclose()


async def test_valid_resets_projected_to_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    row = _row(
        five_reset="2026-07-27T05:00:00Z",
        seven_reset="2026-08-01T00:00:00Z",
    )
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([row])))
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    windows = {w.id: w for w in provider.buckets()[0].snapshot.windows}
    assert windows["lumid-five-hour"].resets_at == datetime(
        2026, 7, 27, 5, 0, 0, tzinfo=UTC
    )
    assert windows["lumid-seven-day"].resets_at == datetime(
        2026, 8, 1, 0, 0, 0, tzinfo=UTC
    )
    await provider.aclose()


async def test_sentinel_reset_is_hidden_independently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    row = _row(
        five_reset="0001-01-01T00:00:00Z",
        seven_reset="2026-08-01T00:00:00Z",
    )
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([row])))
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    windows = {w.id: w for w in provider.buckets()[0].snapshot.windows}
    assert windows["lumid-five-hour"].resets_at is None
    assert windows["lumid-seven-day"].resets_at == datetime(
        2026, 8, 1, 0, 0, 0, tzinfo=UTC
    )
    await provider.aclose()


async def test_zero_time_last_request_is_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    provider = _provider(
        _storage(tmp_path),
        _routes(_user_ok(), _usage_ok([_row() | {"last_ts": "0001-01-01T00:00:00Z"}])),
    )
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    metadata = provider.buckets()[0].metadata
    assert metadata.last_ts is None
    assert metadata.requests_7d == 355
    await provider.aclose()


@pytest.mark.parametrize("reset", [None, "null"])
async def test_absent_or_null_reset_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reset: str | None
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    row = _row()
    if reset == "null":
        row["five_hour_reset"] = None
        row["seven_day_reset"] = None
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([row])))
    result = await provider.refresh(force=True)
    assert result.ok_count == 1
    windows = {w.id: w for w in provider.buckets()[0].snapshot.windows}
    assert windows["lumid-five-hour"].resets_at is None
    assert windows["lumid-seven-day"].resets_at is None
    await provider.aclose()


async def test_no_matching_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(
        storage, _routes(_user_ok(), _usage_ok([_row(email="other@x.com")]))
    )
    result = await provider.refresh(force=True)
    assert result.ok_count == 0
    assert "no_matching_usage" in result.errors
    assert provider.buckets() == []
    await provider.aclose()


async def test_missing_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LUMID_TEST_TOKENS", raising=False)
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([_row()])))
    result = await provider.refresh(force=True)
    assert result.errors == ["missing_token"]
    assert provider.status().error_counts.get("missing_token") == 1
    assert provider.status().last_attempt_at is not None
    await provider.aclose()


async def test_identity_401(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    provider = _provider(storage, _routes(401, _usage_ok([_row()])))
    result = await provider.refresh(force=True)
    assert "identity_failed" in result.errors
    assert provider.buckets() == []
    await provider.aclose()


async def test_usage_403_is_permission_denied_keeps_last_good(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    storage = _storage(tmp_path)
    good = _provider(storage, _routes(_user_ok(), _usage_ok([_row()])))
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
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([_row()])))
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
        return httpx.Response(200, json=_usage_ok([_row(), _row(email="second@x.com")]))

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
        return httpx.Response(200, json=_usage_ok([_row()]))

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
        return httpx.Response(200, json=_usage_ok([_row(), _row(email="second@x.com")]))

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
    provider = _provider(storage, _routes(_user_ok(), _usage_ok([_row()])))
    result = await provider.refresh(force=True)
    # Not in the refresh result / status.
    assert sentinel not in result.model_dump_json()
    assert sentinel not in json.dumps(provider.status().model_dump(mode="json"))
    await provider.aclose()
    # Not anywhere in the sqlite database bytes.
    db_bytes = (tmp_path / "db.sqlite").read_bytes()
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: dict[str, Any]
) -> Any:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    provider = _provider(_storage(tmp_path), _routes(_user_ok(), _usage_ok([row])))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        return provider.buckets()[0]
    finally:
        await provider.aclose()


async def test_cost_and_models_projected_to_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row() | {"cost_cents_7d": 17_570, "models": _models(), "providers": {}}
    metadata = (await _bucket(tmp_path, monkeypatch, row)).metadata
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
    metadata = (await _bucket(tmp_path, monkeypatch, _row())).metadata
    assert metadata.total_cost_7d is None
    assert metadata.model_breakdown is None


async def test_empty_models_and_zero_cost_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row() | {"cost_cents_7d": 0, "models": {}}
    metadata = (await _bucket(tmp_path, monkeypatch, row)).metadata
    assert metadata.total_cost_7d == 0.0
    assert metadata.model_breakdown == []


@pytest.mark.parametrize("models", [None, "oops", ["a", "b"], 3])
async def test_unusable_models_do_not_fail_the_row(
    models: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row() | {"cost_cents_7d": "n/a", "models": models}
    bucket = await _bucket(tmp_path, monkeypatch, row)
    assert bucket.metadata.total_cost_7d is None
    assert bucket.metadata.model_breakdown is None
    assert bucket.metadata.requests_7d == 355


async def test_unusable_model_entries_are_dropped_or_blanked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row() | {
        "models": {
            "ok": {"tokens_7d": 5, "cost_cents_7d": 250},
            "bad-figures": {"tokens_7d": "x", "cost_cents_7d": True},
            "not-a-dict": "oops",
            "": {"tokens_7d": 9, "cost_cents_7d": 9},
        }
    }
    metadata = (await _bucket(tmp_path, monkeypatch, row)).metadata
    assert metadata.model_breakdown is not None
    assert [(m.model, m.tokens, m.cost) for m in metadata.model_breakdown] == [
        ("ok", 5, 2.5),
        ("bad-figures", None, None),
    ]


async def test_users_own_caps_set_the_token_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row(five=1_240_000, seven=1_350_000) | {
        "cap_5h": 1_500_000,
        "cap_7d": 15_000_000,
        "cap_unlimited": False,
    }
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, row)).snapshot.windows
    }
    five, seven = windows["lumid-five-hour"], windows["lumid-seven-day"]
    assert (five.limit_tokens, five.remaining_tokens) == (1_500_000, 260_000)
    assert (seven.limit_tokens, seven.remaining_tokens) == (15_000_000, 13_650_000)


async def test_each_window_takes_its_own_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row(five=1_240_000, seven=1_350_000) | {"cap_5h": 1_500_000}
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, row)).snapshot.windows
    }
    assert windows["lumid-five-hour"].limit_tokens == 1_500_000
    assert windows["lumid-seven-day"].limit_tokens == 20_000_000


@pytest.mark.parametrize(
    "caps",
    [
        {},
        {"cap_5h": None, "cap_7d": None},
        {"cap_5h": 0, "cap_7d": -1},
        {"cap_5h": "big", "cap_7d": "bigger"},
        {"cap_5h": 10**400, "cap_7d": 1e20},
        {"cap_5h": 0.5, "cap_7d": 2.0**63},
        {"cap_5h": 1_500_000, "cap_7d": 15_000_000, "cap_unlimited": True},
    ],
)
async def test_common_caps_stand_in_without_usable_user_caps(
    caps: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row(five=1_240_000, seven=1_350_000) | caps
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, row)).snapshot.windows
    }
    assert windows["lumid-five-hour"].limit_tokens == 2_000_000
    assert windows["lumid-five-hour"].remaining_tokens == 760_000
    assert windows["lumid-seven-day"].limit_tokens == 20_000_000


async def test_caps_at_the_ends_of_the_usable_range_are_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    largest = 2.0**63 - 1024
    row = _row() | {"cap_5h": 1, "cap_7d": largest}
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, row)).snapshot.windows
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
        return httpx.Response(200, json=_usage_ok([_row()]))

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
    row = _row() | {"cap_5h": 1_500_000, "cap_7d": 15_000_000, "cap_unlimited": "yes"}
    windows = {
        w.id: w for w in (await _bucket(tmp_path, monkeypatch, row)).snapshot.windows
    }
    assert windows["lumid-five-hour"].limit_tokens == 1_500_000


async def test_fractional_cents_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _row() | {
        "cost_cents_7d": 0.4,
        "models": {"tiny": {"tokens_7d": 10, "cost_cents_7d": 0.4}},
    }
    metadata = (await _bucket(tmp_path, monkeypatch, row)).metadata
    assert metadata.total_cost_7d == pytest.approx(0.004)
    assert metadata.model_breakdown is not None
    assert metadata.model_breakdown[0].cost == pytest.approx(0.004)


async def test_non_finite_fractional_and_oversized_figures_are_unusable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    row = _row() | {
        "cap_5h": "INF",
        "cost_cents_7d": "INF",
        "models": {
            "m": {"tokens_7d": 5.5, "cost_cents_7d": "INF"},
            "huge": {"tokens_7d": 10**400, "cost_cents_7d": 10**400},
        },
    }
    body = json.dumps(_usage_ok([row])).replace('"INF"', "1e999")
    provider = _provider(_storage(tmp_path), _routes(_user_ok(), body))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        bucket = provider.buckets()[0]
    finally:
        await provider.aclose()
    assert bucket.snapshot.windows[0].limit_tokens == 2_000_000
    assert bucket.metadata.total_cost_7d is None
    assert bucket.metadata.model_breakdown is not None
    assert [(m.tokens, m.cost) for m in bucket.metadata.model_breakdown] == [
        (None, None),
        (None, None),
    ]
