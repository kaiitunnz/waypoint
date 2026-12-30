"""OpenCode Go usage provider: three windows, lenient parsing, errors, key replacement and secrecy."""

import asyncio
import json
import logging
import os
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from test_usage_provider_lumid import _provider as _lumid_provider
from test_usage_provider_lumid import (
    _routes,
    _usage,
    _usage_ok,
    _user_ok,
)
from waypoint.api import create_app
from waypoint.credentials import Credentials
from waypoint.runtime import SessionRuntime
from waypoint.schemas import (
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.settings import OpenCodeGoUsageProviderConfig, Settings
from waypoint.storage import Storage
from waypoint.telemetry.aggregate import ALL_TIME_RANGE
from waypoint.telemetry.facts import TelemetryFactKind, TelemetryFilter
from waypoint.telemetry.ingest import TelemetryIngester
from waypoint.usage_providers.opencode_go import OpenCodeGoUsageProvider
from waypoint.usage_providers.registry import build_providers
from waypoint.usage_providers.service import UsageProviderService

pytestmark = pytest.mark.asyncio

_ENV = "OCGO_TEST_KEY"
_URL = "https://opencode.ai/inference/go/v1/usage"
_ME_URL = "https://opencode.ai/console/api/v2/me"
_ROLLING_RESET = datetime(2026, 12, 16, 15, 50, 6, tzinfo=UTC)
_WEEKLY_RESET = datetime(2026, 12, 21, 0, 0, 0, tzinfo=UTC)
_MONTHLY_RESET = datetime(2027, 1, 15, 14, 25, 10, tzinfo=UTC)


def _meter(
    percent: Any = 1,
    *,
    status: Any = "ok",
    resets: Any = "2026-12-16T15:50:06.000Z",
) -> dict[str, Any]:
    return {"status": status, "percent": percent, "resetsAt": resets}


def _body(**meters: Any) -> dict[str, Any]:
    usage: dict[str, Any] = {
        "rolling": _meter(1, resets="2026-12-16T15:50:06.000Z"),
        "weekly": _meter(11, resets="2026-12-21T00:00:00.000Z"),
        "monthly": _meter(5, resets="2027-01-15T14:25:10.000Z"),
    }
    usage.update(meters)
    return {"usage": usage}


Handler = (
    Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[Any, Any, httpx.Response]]
)


def _provider(
    storage: Storage,
    handler: Handler,
    *,
    provider_id: str = "opencode-go",
    label: str = "OpenCode Go",
    token_env: str = _ENV,
    token_source: Callable[[str], str] | None = None,
) -> OpenCodeGoUsageProvider:
    return OpenCodeGoUsageProvider(
        provider_id=provider_id,
        label=label,
        token_env=token_env,
        token_source=token_source or (lambda name: os.environ.get(name, "")),
        store=storage.usage_providers,
        http_timeout=5.0,
        refresh_interval_seconds=300,
        transport=httpx.MockTransport(handler),
    )


def _storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "db.sqlite")


def _personal(email: Any = "ada@example.com") -> dict[str, Any]:
    return {
        "workspace": {"id": "wrk_1", "name": "Ada workspace"},
        "credential": {
            "kind": "personal_key",
            "user": {"id": "usr_1", "email": email},
            "key_id": "key_1",
            "key_prefix": "ocgo_abc",
            "expires_at": None,
        },
        "effective_role": "owner",
        "permissions": ["usage:read"],
        "scopes": ["usage:read"],
        "links": {"self": "https://opencode.ai/console/api/v2/me"},
    }


def _service(name: Any = "Ada Service") -> dict[str, Any]:
    return {
        "workspace": {"id": "wrk_1", "name": "Ada workspace"},
        "credential": {
            "kind": "service_key",
            "service_account": {"id": "svc_1", "name": name},
            "key_id": "key_1",
            "key_prefix": "ocgo_abc",
            "expires_at": None,
        },
        "effective_role": "owner",
        "permissions": ["usage:read"],
        "scopes": ["usage:read"],
        "links": {"self": "https://opencode.ai/console/api/v2/me"},
    }


def _ok_handler(
    body: Any = None, *, me: Any = None
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == _ME_URL:
            if isinstance(me, Exception):
                raise me
            if isinstance(me, httpx.Response):
                return me
            if me is None:
                return httpx.Response(404)
            return httpx.Response(200, json=me)
        assert str(request.url) == _URL
        return httpx.Response(200, json=body if body is not None else _body())

    return handler


async def test_success_publishes_the_three_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    storage = _storage(tmp_path)
    provider = _provider(storage, _ok_handler())
    try:
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.error_count, result.errors) == (1, 0, [])
        assert len(provider.buckets()) == 1
        bucket = provider.buckets()[0]
        assert bucket.provider_id == "opencode-go"
        assert bucket.provider_type == "opencode_go"
        assert bucket.account_label == "OpenCode Go"
        assert bucket.account_key.startswith("hmac:v1:")
        assert bucket.snapshot.source_id == "opencode_go"
        assert [
            (w.id, w.label, w.window_minutes, w.used_percent, w.resets_at, w.scope)
            for w in bucket.snapshot.windows
        ] == [
            ("opencode-go-rolling", "5h", 300, 1.0, _ROLLING_RESET, None),
            ("opencode-go-weekly", "Weekly", 10080, 11.0, _WEEKLY_RESET, None),
            ("opencode-go-monthly", "Monthly", None, 5.0, _MONTHLY_RESET, None),
        ]
        assert all(
            w.used_tokens is None and w.limit_tokens is None
            for w in bucket.snapshot.windows
        )
        assert bucket.metadata.requests_7d is None
        assert bucket.metadata.total_cost_7d is None
    finally:
        await provider.aclose()


async def test_personal_key_names_the_account_with_the_owner_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(
        _storage(tmp_path), _ok_handler(me=_personal("ada.lovelace@example.com"))
    )
    try:
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.error_count, result.errors) == (1, 0, [])
        (bucket,) = provider.buckets()
        assert bucket.account_label == "ada.lovelace@example.com"
        assert provider.status().provider_label == "OpenCode Go"
        assert [w.used_percent for w in bucket.snapshot.windows] == [1.0, 11.0, 5.0]
    finally:
        await provider.aclose()


async def test_service_key_names_the_account_with_the_service_account_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(_storage(tmp_path), _ok_handler(me=_service("Ada Service")))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        assert [b.account_label for b in provider.buckets()] == ["Ada Service"]
        assert provider.status().provider_label == "OpenCode Go"
    finally:
        await provider.aclose()


async def test_printable_names_keep_accents_and_emoji(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(_storage(tmp_path), _ok_handler(me=_service("Zoë 🚀")))
    try:
        assert (await provider.refresh(force=True)).ok_count == 1
        assert [b.account_label for b in provider.buckets()] == ["Zoë 🚀"]
    finally:
        await provider.aclose()


async def test_a_half_emoji_service_name_falls_back_and_later_refreshes_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    calls = {"usage": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/console/api/v2/me":
            body = json.dumps(
                {
                    "credential": {
                        "kind": "service_key",
                        "service_account": {"id": "svc_1", "name": "bot \ud83d"},
                    }
                }
            )
            return httpx.Response(
                200,
                content=body.encode("ascii"),
                headers={"content-type": "application/json"},
            )
        calls["usage"] += 1
        percent = 1 if calls["usage"] == 1 else 42
        return httpx.Response(200, json=_body(rolling=_meter(percent)))

    provider = _provider(_storage(tmp_path), handler)
    try:
        first = await provider.refresh(force=True)
        assert first.ok_count == 1
        assert provider.buckets()[0].account_label == "OpenCode Go"
        assert provider.buckets()[0].snapshot.windows[0].used_percent == 1.0
        second = await provider.refresh(force=True)
        assert second.ok_count == 1
        assert provider.buckets()[0].account_label == "OpenCode Go"
        assert provider.buckets()[0].snapshot.windows[0].used_percent == 42.0
        assert provider.status().error_counts == {}
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "me",
    [
        pytest.param(httpx.Response(503, json={"error": "down"}), id="503"),
        pytest.param(httpx.Response(401, json={"type": "error"}), id="401"),
        pytest.param(
            httpx.Response(429, json={"error": "slow down"}), id="rate limited"
        ),
        pytest.param(httpx.Response(200, text="not json"), id="not json"),
        pytest.param([], id="list body"),
        pytest.param(_personal(None), id="null email"),
        pytest.param(_personal(""), id="empty email"),
        pytest.param(_personal("   "), id="blank email"),
        pytest.param(_service(None), id="null service name"),
        pytest.param(_service(" "), id="blank service name"),
        pytest.param(
            {"credential": {"kind": "other", "user": {"email": "x@example.com"}}},
            id="unknown kind",
        ),
        pytest.param({"credential": None}, id="no credential"),
        pytest.param(httpx.ConnectError("refused"), id="connect error"),
        pytest.param(httpx.ReadTimeout("slow"), id="timeout"),
    ],
)
async def test_an_unusable_name_falls_back_to_the_label_and_keeps_health(
    me: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(_storage(tmp_path), _ok_handler(me=me))
    try:
        result = await provider.refresh(force=True)
        assert (result.ok_count, result.error_count, result.errors) == (1, 0, [])
        (bucket,) = provider.buckets()
        assert bucket.account_label == "OpenCode Go"
        assert [w.used_percent for w in bucket.snapshot.windows] == [1.0, 11.0, 5.0]
        status = provider.status()
        assert status.result_counts == {"success": 1}
        assert status.error_counts == {}
        assert status.last_success_at is not None
        assert status.stale is False
    finally:
        await provider.aclose()


async def test_a_failed_usage_read_does_not_look_up_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/inference/go/v1/usage":
            return httpx.Response(500, json={"error": "down"})
        return httpx.Response(200, json=_personal("ada@example.com"))

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["usage_unavailable"]
        assert paths == ["/inference/go/v1/usage"]
    finally:
        await provider.aclose()


async def test_a_name_retry_updates_the_card_after_limits_are_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    storage = _storage(tmp_path)
    state: dict[str, Any] = {"me_calls": 0, "stored_at_me": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/console/api/v2/me":
            state["me_calls"] += 1
            state["stored_at_me"].append(
                [
                    (snapshot.account_label, len(snapshot.snapshot.windows))
                    for snapshot in storage.usage_providers.load_snapshots(
                        "opencode-go"
                    )
                ]
            )
            if state["me_calls"] == 1:
                return httpx.Response(503)
            return httpx.Response(200, json=_personal("ada.lovelace@example.com"))
        assert str(request.url) == _URL
        return httpx.Response(200, json=_body(rolling=_meter(42)))

    provider = _provider(storage, handler)
    try:
        first = await provider.refresh(force=True)
        assert first.ok_count == 1
        account_key = provider.buckets()[0].account_key
        assert provider.buckets()[0].account_label == "OpenCode Go"
        assert provider.status().error_counts == {}

        second = await provider.refresh(force=True)
        assert second.ok_count == 1
        (bucket,) = provider.buckets()
        assert bucket.account_key == account_key
        assert bucket.account_label == "ada.lovelace@example.com"
        assert bucket.snapshot.windows[0].used_percent == 42.0
        status = provider.status()
        assert status.result_counts == {"success": 1}
        assert status.error_counts == {}
        assert state["me_calls"] == 2
        assert state["stored_at_me"] == [
            [("OpenCode Go", 3)],
            [("OpenCode Go", 3)],
        ]
    finally:
        await provider.aclose()


async def test_the_name_is_read_once_per_run_once_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/console/api/v2/me":
            return httpx.Response(200, json=_personal("ada@example.com"))
        return httpx.Response(200, json=_body())

    provider = _provider(_storage(tmp_path), handler)
    try:
        for _ in range(3):
            assert (await provider.refresh(force=True)).ok_count == 1
        assert paths.count("/console/api/v2/me") == 1
        assert paths.count("/inference/go/v1/usage") == 3
        assert provider.buckets()[0].account_label == "ada@example.com"
    finally:
        await provider.aclose()


async def test_restart_with_the_name_endpoint_down_shows_the_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "key_one")
    storage = _storage(tmp_path)
    first = _provider(storage, _ok_handler(me=_personal("old@example.com")))
    try:
        assert (await first.refresh(force=True)).ok_count == 1
        account_key = first.buckets()[0].account_key
        assert first.buckets()[0].account_label == "old@example.com"
    finally:
        await first.aclose()

    monkeypatch.setenv(_ENV, "key_two")
    restarted = _provider(storage, _ok_handler(me=httpx.Response(503)))
    restarted.load_durable()
    assert [b.account_key for b in restarted.buckets()] == [account_key]
    assert [b.account_label for b in restarted.buckets()] == ["OpenCode Go"]
    try:
        result = await restarted.refresh(force=True)
        assert result.ok_count == 1
        (bucket,) = restarted.buckets()
        assert bucket.account_key == account_key
        assert bucket.account_label == "OpenCode Go"
        assert restarted.status().result_counts == {"success": 1}
        assert restarted.status().error_counts == {}
    finally:
        await restarted.aclose()
    assert [
        snapshot.account_label
        for snapshot in storage.usage_providers.load_snapshots("opencode-go")
    ] == ["OpenCode Go"]


async def test_restart_with_both_endpoints_down_shows_the_label_after_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "key_one")
    storage = _storage(tmp_path)
    first = _provider(storage, _ok_handler(me=_personal("old@example.com")))
    try:
        assert (await first.refresh(force=True)).ok_count == 1
        account_key = first.buckets()[0].account_key
    finally:
        await first.aclose()

    settings = Settings(
        data_dir=tmp_path / "data",
        usage_providers=[
            {"id": "opencode-go", "type": "opencode_go", "token_env": "OCGO_CFG_KEY"}
        ],
    )
    settings.ensure_dirs()
    runtime = SessionRuntime(settings, storage)
    now = datetime.now(UTC)
    storage.create_session(
        SessionRecord(
            id="sess",
            backend="codex",
            source=SessionSource.MANAGED,
            title="Session",
            cwd="/tmp",
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path="/tmp/sess.raw",
            structured_log_path="/tmp/sess.json",
            usage_limit_source="usage_provider",
            usage_provider_id="opencode-go",
            usage_provider_account_key=account_key,
            rate_limit_usage=SessionRateLimitUsage(
                origin="usage_provider",
                source="opencode_go",
                source_label="OpenCode Go — old@example.com",
                updated_at=now,
                windows=[],
            ),
        )
    )

    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        await release.wait()
        return httpx.Response(503, json={"error": "down"})

    restarted = _provider(storage, handler)
    service = UsageProviderService(
        [restarted], observer=runtime._project_provider_sessions
    )
    await service.start()
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        before = storage.get_session("sess")
        assert before is not None and before.rate_limit_usage is not None
        assert before.rate_limit_usage.source_label == "OpenCode Go — old@example.com"
        release.set()
        session = None
        for _ in range(100):
            await asyncio.sleep(0.01)
            session = storage.get_session("sess")
            if (
                session is not None
                and session.rate_limit_usage is not None
                and session.rate_limit_usage.source_label == "OpenCode Go"
            ):
                break
        assert session is not None and session.rate_limit_usage is not None
        assert session.rate_limit_usage.source_label == "OpenCode Go"
    finally:
        release.set()
        await service.stop()


async def test_two_entries_with_the_same_email_keep_two_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    storage = _storage(tmp_path)
    handler = _ok_handler(me=_personal("ada.lovelace@example.com"))
    first = _provider(storage, handler, provider_id="ocgo-a", label="OpenCode Go")
    second = _provider(storage, handler, provider_id="ocgo-b", label="OpenCode Go")
    try:
        assert (await first.refresh(force=True)).ok_count == 1
        assert (await second.refresh(force=True)).ok_count == 1
        cards = UsageProviderService([first, second]).dashboard_buckets()
        assert [card.account_label for card in cards] == [
            "ada.lovelace@example.com",
            "ada.lovelace@example.com",
        ]
        assert len({card.account_key for card in cards}) == 2
        assert [card.provider_id for card in cards] == ["ocgo-a", "ocgo-b"]
    finally:
        await first.aclose()
        await second.aclose()


async def test_a_changed_name_under_the_same_account_key_reaches_every_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "key_one")
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/console/api/v2/me":
            auth = request.headers.get("Authorization")
            if auth == "Bearer key_one":
                return httpx.Response(200, json=_personal("old@example.com"))
            if auth == "Bearer key_two":
                return httpx.Response(200, json=_personal("new@example.com"))
            return httpx.Response(401)
        return httpx.Response(200, json=_body())

    first = _provider(storage, handler)
    try:
        await first.refresh(force=True)
        account_key = first.buckets()[0].account_key
        assert first.buckets()[0].account_label == "old@example.com"
    finally:
        await first.aclose()

    monkeypatch.setenv(_ENV, "key_two")
    changed = _provider(storage, handler)
    changed.load_durable()
    try:
        result = await changed.refresh(force=True)
        assert result.ok_count == 1
        (bucket,) = changed.buckets()
        assert bucket.account_key == account_key
        assert bucket.account_label == "new@example.com"

        settings = Settings(data_dir=tmp_path / "data")
        settings.ensure_dirs()
        runtime = SessionRuntime(settings, storage)
        now = datetime.now(UTC)
        storage.create_session(
            SessionRecord(
                id="sess",
                backend="codex",
                source=SessionSource.MANAGED,
                title="Session",
                cwd="/tmp",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
                last_event_at=now,
                raw_log_path="/tmp/sess.raw",
                structured_log_path="/tmp/sess.json",
                usage_limit_source="usage_provider",
                usage_provider_id="opencode-go",
                usage_provider_account_key=account_key,
            )
        )
        service = UsageProviderService(
            [changed], observer=runtime._project_provider_sessions
        )
        cards = service.dashboard_buckets()
        assert [(c.provider_id, c.account_label) for c in cards] == [
            ("opencode-go", "new@example.com")
        ]
        options = service.options()
        assert options[0].accounts[0].account_label == "new@example.com"
        await service.refresh_one("opencode-go", force=True)
        session = storage.get_session("sess")
        assert session is not None
        assert session.rate_limit_usage is not None
        assert session.rate_limit_usage.source_label == "OpenCode Go — new@example.com"
    finally:
        await changed.aclose()


@pytest.mark.parametrize("percent", [100, 93, None, "nope", -1])
async def test_rate_limited_meter_shows_used_up(
    percent: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(
        _storage(tmp_path),
        _ok_handler(_body(rolling=_meter(percent, status="rate-limited"))),
    )
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        windows = provider.buckets()[0].snapshot.windows
        assert (windows[0].used_percent, windows[0].resets_at) == (
            100.0,
            _ROLLING_RESET,
        )
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "malformed",
    [
        None,
        "oops",
        [],
        {},
        _meter(None),
        _meter("11"),
        _meter(True),
        _meter(-1),
    ],
    ids=[
        "null",
        "string",
        "list",
        "empty",
        "no percent",
        "string percent",
        "bool percent",
        "negative",
    ],
)
@pytest.mark.parametrize("position", ["rolling", "weekly", "monthly"])
async def test_a_missing_or_malformed_meter_is_left_out(
    position: str,
    malformed: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    body = _body(**{position: malformed})
    provider = _provider(_storage(tmp_path), _ok_handler(body))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        ids = [w.id for w in provider.buckets()[0].snapshot.windows]
        assert ids == [
            window_id
            for meter, window_id in (
                ("rolling", "opencode-go-rolling"),
                ("weekly", "opencode-go-weekly"),
                ("monthly", "opencode-go-monthly"),
            )
            if meter != position
        ]
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    ("meter", "used_percent"),
    [
        pytest.param(_meter(7, status="unknown"), 7.0, id="unknown status"),
        pytest.param(_meter(7, status=None), 7.0, id="no status"),
        pytest.param(
            {"percent": 7, "resetsAt": "2026-12-16T15:50:06.000Z"},
            7.0,
            id="absent status",
        ),
        pytest.param(_meter(101), 100.0, id="over 100"),
        pytest.param(
            _meter(150, status="rate-limited"), 100.0, id="over 100 rate-limited"
        ),
    ],
)
async def test_a_meter_keeps_its_percent_whatever_its_status_and_caps_above_100(
    meter: dict[str, Any],
    used_percent: float,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(_storage(tmp_path), _ok_handler(_body(rolling=meter)))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        windows = provider.buckets()[0].snapshot.windows
        assert windows[0].used_percent == used_percent
        assert windows[0].resets_at == _ROLLING_RESET
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "body",
    [
        {"usage": {}},
        {"usage": {"rolling": _meter(None)}},
        {"usage": "oops"},
        {},
        [],
    ],
)
async def test_no_usable_meter_is_usage_unavailable(
    body: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(_storage(tmp_path), _ok_handler(body))
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["usage_unavailable"]
        assert provider.buckets() == []
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "bad_reset",
    [
        "not a time",
        None,
        "",
        42,
        "2026-12-16T15:50:06",
        "0001-01-01T00:00:00+14:00",
        "9999-12-31T23:59:59-14:00",
    ],
)
async def test_a_bad_reset_hides_only_that_reset(
    bad_reset: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    body = _body(weekly=_meter(11, resets=bad_reset))
    provider = _provider(_storage(tmp_path), _ok_handler(body))
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        rolling, weekly, monthly = provider.buckets()[0].snapshot.windows
        assert rolling.resets_at == _ROLLING_RESET
        assert weekly.resets_at is None
        assert weekly.used_percent == 11.0
        assert monthly.resets_at == _MONTHLY_RESET
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, "identity_failed"), (403, "permission_denied")],
)
async def test_auth_and_entitlement_errors_use_their_states(
    status: int, error: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"type": "error"})

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.errors == [error]
        assert provider.status().error_counts == {error: 1}
        assert provider.buckets() == []
    finally:
        await provider.aclose()


@pytest.mark.parametrize("status", [429, 500, 404, 204])
async def test_other_failures_are_usage_unavailable(
    status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")

    def handler(request: httpx.Request) -> httpx.Response:
        if status == 204:
            return httpx.Response(204)
        return httpx.Response(status, json={"error": "nope"})

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["usage_unavailable"]
    finally:
        await provider.aclose()


async def test_a_redirect_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "opencode.ai":
            return httpx.Response(302, headers={"Location": "https://evil.example/x"})
        return httpx.Response(200, json=_body())

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["usage_unavailable"]
        assert len(requests) == 1
        assert str(requests[0].url) == _URL
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
    ],
    ids=["timeout", "connect"],
)
async def test_transport_failures_are_network(
    exc: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")

    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["network"]
    finally:
        await provider.aclose()


@pytest.mark.parametrize("value", [None, "", "   "])
async def test_missing_or_empty_variable_is_missing_token(
    value: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if value is None:
        monkeypatch.delenv(_ENV, raising=False)
    else:
        monkeypatch.setenv(_ENV, value)
    provider = _provider(_storage(tmp_path), _ok_handler())
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["missing_token"]
        assert provider.status().error_counts == {"missing_token": 1}
        assert provider.status().last_attempt_at is not None
        assert provider.buckets() == []
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "token",
    ["smart\u2019quote", "zero\u200bwidth", "line\nbreak"],
    ids=["smart quote", "zero-width space", "newline"],
)
async def test_a_non_printable_key_fails_without_a_request(
    token: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, token)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_body())

    provider = _provider(_storage(tmp_path), handler)
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["identity_failed"]
        assert provider.status().error_counts == {"identity_failed": 1}
        assert provider.buckets() == []
        assert requests == []
    finally:
        await provider.aclose()


async def test_token_source_is_the_only_token_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    provider = _provider(
        _storage(tmp_path), _ok_handler(), token_source=lambda _name: ""
    )
    try:
        result = await provider.refresh(force=True)
        assert result.errors == ["missing_token"]
        assert provider.status().error_counts == {"missing_token": 1}
        assert provider.buckets() == []
    finally:
        await provider.aclose()


async def test_status_tracks_attempts_errors_and_staleness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"error": "down"})
        return httpx.Response(200, json=_body())

    storage = _storage(tmp_path)
    provider = _provider(storage, handler)
    try:
        first = await provider.refresh(force=True)
        status = provider.status()
        assert status.last_attempt_at == first.last_attempt_at
        assert status.last_success_at == first.last_success_at
        assert status.last_success_at == provider.buckets()[0].last_success_at
        assert status.stale is False
        assert status.result_counts == {"success": 1}
        assert status.error_counts == {}
        first_success = status.last_success_at
        assert first_success is not None

        state["status"] = 500
        failed = await provider.refresh(force=True)
        status = provider.status()
        assert status.last_attempt_at == failed.last_attempt_at
        assert status.last_success_at == first_success
        assert failed.last_success_at == first_success
        assert status.stale is False
        assert status.result_counts == {"usage_unavailable": 1}
        assert status.error_counts == {"usage_unavailable": 1}

        await asyncio.sleep(0.01)
        state["status"] = 200
        recovered = await provider.refresh(force=True)
        status = provider.status()
        assert status.last_attempt_at == recovered.last_attempt_at
        assert status.last_success_at == recovered.last_success_at
        assert status.last_attempt_at is not None
        assert status.last_success_at is not None
        assert status.last_attempt_at > first_success
        assert status.last_success_at > first_success
        assert status.stale is False
        assert status.result_counts == {"success": 1}
        assert status.error_counts == {}
    finally:
        await provider.aclose()

    reopened = _provider(storage, _ok_handler())
    reopened.load_durable()
    try:
        status = reopened.status()
        assert status.last_attempt_at is None
        assert status.last_success_at is None
        assert status.stale is True
    finally:
        await reopened.aclose()


async def test_a_failed_read_keeps_the_last_good_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"error": "down"})
        return httpx.Response(200, json=_body())

    storage = _storage(tmp_path)
    provider = _provider(storage, handler)
    try:
        await provider.refresh(force=True)
        first = provider.buckets()[0]
        state["status"] = 500
        result = await provider.refresh(force=True)
        assert result.errors == ["usage_unavailable"]
        assert provider.buckets() == [first]
    finally:
        await provider.aclose()
    # A fresh instance keeps the durable last-good card after a failed read.
    reopened = _provider(storage, handler)
    reopened.load_durable()
    try:
        await reopened.refresh(force=True)
        assert [b.account_key for b in reopened.buckets()] == [first.account_key]
    finally:
        await reopened.aclose()


async def test_replacing_the_key_keeps_the_account_and_its_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _storage(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization")
        if auth == "Bearer key_one":
            return httpx.Response(200, json=_body(rolling=_meter(1)))
        if auth == "Bearer key_two":
            return httpx.Response(200, json=_body(rolling=_meter(42)))
        return httpx.Response(401, json={"type": "error"})

    monkeypatch.setenv(_ENV, "key_one")
    provider = _provider(storage, handler)
    try:
        await provider.refresh(force=True)
        account_key = provider.buckets()[0].account_key
        monkeypatch.setenv(_ENV, "key_two")
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        # Same entry, same account key, new reading.
        (bucket,) = provider.buckets()
        assert bucket.account_key == account_key
        assert bucket.snapshot.windows[0].used_percent == 42.0
    finally:
        await provider.aclose()
    # Replacing the key with one that fails still keeps the last-good card.
    monkeypatch.setenv(_ENV, "key_three")
    failing_provider = _provider(storage, handler)
    failing_provider.load_durable()
    try:
        result = await failing_provider.refresh(force=True)
        assert result.errors == ["identity_failed"]
        assert [b.account_key for b in failing_provider.buckets()] == [account_key]
    finally:
        await failing_provider.aclose()


async def test_changing_an_entry_type_drops_the_old_provider_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    storage = _storage(tmp_path)
    lumid = _lumid_provider(
        storage, _routes(_user_ok(), _usage_ok(_usage())), provider_id="shared"
    )
    try:
        assert (await lumid.refresh(force=True)).ok_count == 1
        assert [b.provider_type for b in lumid.buckets()] == ["lumid"]
    finally:
        await lumid.aclose()

    ocgo = _provider(storage, _ok_handler(), provider_id="shared")
    ocgo.load_durable()
    assert ocgo.buckets() == []
    try:
        result = await ocgo.refresh(force=True)
        assert result.ok_count == 1
        assert [b.provider_type for b in ocgo.buckets()] == ["opencode_go"]
        assert [b.account_label for b in ocgo.buckets()] == ["OpenCode Go"]
    finally:
        await ocgo.aclose()


async def test_changing_an_entry_type_drops_the_old_card_when_the_new_key_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LUMID_TEST_TOKENS", "tok_a")
    monkeypatch.setenv(_ENV, "ocgo_key_a")
    storage = _storage(tmp_path)
    lumid = _lumid_provider(
        storage, _routes(_user_ok(), _usage_ok(_usage())), provider_id="shared"
    )
    try:
        assert (await lumid.refresh(force=True)).ok_count == 1
    finally:
        await lumid.aclose()

    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"type": "error"})

    ocgo = _provider(storage, refused, provider_id="shared")
    ocgo.load_durable()
    assert ocgo.buckets() == []
    try:
        result = await ocgo.refresh(force=True)
        assert result.errors == ["identity_failed"]
        assert ocgo.buckets() == []
    finally:
        await ocgo.aclose()


async def test_two_entries_side_by_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        usage_providers=[
            {
                "id": "ocgo-personal",
                "type": "opencode_go",
                "token_env": "OCGO_TEST_KEY",
                "label": "OpenCode Go Personal",
            },
            {
                "id": "ocgo-work",
                "type": "opencode_go",
                "token_env": "OCGO_TEST_KEY_2",
                "label": "OpenCode Go Work",
            },
        ]
    )
    assert all(
        isinstance(cfg, OpenCodeGoUsageProviderConfig)
        for cfg in settings.usage_providers
    )
    monkeypatch.setenv("OCGO_TEST_KEY", "personal_key")
    monkeypatch.setenv("OCGO_TEST_KEY_2", "work_key")
    credentials = Credentials.capture(settings)
    assert credentials.get("OCGO_TEST_KEY") == "personal_key"
    assert credentials.get("OCGO_TEST_KEY_2") == "work_key"
    built = build_providers(
        settings, _storage(tmp_path).usage_providers, 5.0, credentials
    )
    assert [type(p).__name__ for p in built] == [
        "OpenCodeGoUsageProvider",
        "OpenCodeGoUsageProvider",
    ]
    assert [p.label for p in built] == [
        "OpenCode Go Personal",
        "OpenCode Go Work",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer personal_key":
            return httpx.Response(200, json=_body(rolling=_meter(1)))
        if request.headers["Authorization"] == "Bearer work_key":
            return httpx.Response(
                200, json=_body(rolling=_meter(55), weekly=_meter(60))
            )
        return httpx.Response(401)

    storage = _storage(tmp_path)
    personal = _provider(
        storage,
        handler,
        provider_id="ocgo-personal",
        label="OpenCode Go Personal",
        token_env="OCGO_TEST_KEY",
        token_source=credentials.get,
    )
    work = _provider(
        storage,
        handler,
        provider_id="ocgo-work",
        label="OpenCode Go Work",
        token_env="OCGO_TEST_KEY_2",
        token_source=credentials.get,
    )
    try:
        assert (await personal.refresh(force=True)).ok_count == 1
        assert (await work.refresh(force=True)).ok_count == 1
        (a,) = personal.buckets()
        (b,) = work.buckets()
        assert a.account_label == "OpenCode Go Personal"
        assert b.account_label == "OpenCode Go Work"
        assert a.account_key != b.account_key
        assert [w.used_percent for w in a.snapshot.windows] == [1.0, 11.0, 5.0]
        assert [(w.id, w.used_percent) for w in b.snapshot.windows] == [
            ("opencode-go-rolling", 55.0),
            ("opencode-go-weekly", 60.0),
            ("opencode-go-monthly", 5.0),
        ]
    finally:
        await personal.aclose()
        await work.aclose()


async def test_key_never_appears_in_logs_store_api_or_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sentinel = "ocgo_live_SENTINEL_SECRET_9f2c"
    dropped = {
        "workspace": "WORKSPACE_SENTINEL_7c1a",
        "key_id": "KEY_ID_SENTINEL_4d2b",
        "key_prefix": "KEY_PREFIX_SENTINEL_8e3f",
        "scopes": "SCOPE_SENTINEL_2b9d",
        "permissions": "PERMISSION_SENTINEL_6f0c",
        "effective_role": "ROLE_SENTINEL_5a1e",
        "links": "LINK_SENTINEL_9c3d",
    }
    meta = _personal("ada@example.com")
    meta["workspace"] = {"id": dropped["workspace"], "name": dropped["workspace"]}
    meta["credential"]["key_id"] = dropped["key_id"]
    meta["credential"]["key_prefix"] = dropped["key_prefix"]
    meta["effective_role"] = dropped["effective_role"]
    meta["permissions"] = [dropped["permissions"]]
    meta["scopes"] = [dropped["scopes"]]
    meta["links"] = {"self": dropped["links"]}
    monkeypatch.setenv(_ENV, sentinel)
    settings = Settings(
        data_dir=tmp_path / "data",
        telemetry_enabled=True,
        usage_providers=[
            {
                "id": "opencode-go",
                "type": "opencode_go",
                "token_env": _ENV,
            }
        ],
    )
    settings.ensure_dirs()
    storage = Storage(settings.database_path)
    provider = _provider(storage, _ok_handler(me=meta))
    caplog.set_level(logging.DEBUG)
    try:
        result = await provider.refresh(force=True)
        assert result.ok_count == 1
        status_json = json.dumps(provider.status().model_dump(mode="json"))
        result_json = result.model_dump_json()
        snapshot = provider.buckets()[0]
        assert snapshot.account_label == "ada@example.com"
        snapshot_json = snapshot.model_dump_json()
    finally:
        await provider.aclose()
    absent = [sentinel, *dropped.values()]
    collected = "\n".join(
        [
            *(record.getMessage() for record in caplog.records),
            result_json,
            status_json,
            snapshot_json,
        ]
    )
    assert all(value not in collected for value in absent)

    # Stored rows and identity key.
    data_dir = tmp_path / "data"
    db_files = sorted(data_dir.glob("waypoint.db*"))
    assert db_files
    db_bytes = b"".join(path.read_bytes() for path in db_files)
    assert snapshot.account_key.encode() in db_bytes
    assert all(value.encode() not in db_bytes for value in absent)
    key_file = data_dir / "usage_provider_identity.key"
    assert all(value.encode() not in key_file.read_bytes() for value in absent)

    # Telemetry fact.
    ingester = TelemetryIngester(storage)
    ingester.ingest_provider_usage(snapshot)
    await ingester.start()
    await ingester.stop()
    rows = storage.telemetry.query_facts(
        TelemetryFactKind.LIMIT_SNAPSHOT, ALL_TIME_RANGE, TelemetryFilter()
    )
    assert rows
    telemetry_json = json.dumps(rows, default=str)
    assert all(value not in telemetry_json for value in absent)

    # API response.
    app = create_app(settings)
    token = app.state.context.tokens.issue().token
    runtime = app.state.context.runtime
    provider2 = _provider(storage, _ok_handler(me=meta))
    provider2.load_durable()
    runtime.usage_providers = UsageProviderService([provider2])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get(
            "/api/usage", headers={"Authorization": f"Bearer {token}"}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["buckets"]
    assert all(value not in resp.text for value in absent)
    await provider2.aclose()
