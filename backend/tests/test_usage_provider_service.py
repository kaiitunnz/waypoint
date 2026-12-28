"""UsageProviderService + dashboard composition + telemetry ingest seam."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from waypoint.schemas import (
    ProviderRateLimitUsage,
    ProviderRefreshResult,
    ProviderUsageSnapshot,
    ProviderUsageStatus,
    SessionRateLimitUsage,
    SessionRecord,
    SessionStatus,
    UsageWindow,
)
from waypoint.storage import Storage
from waypoint.telemetry.aggregate import ALL_TIME_RANGE
from waypoint.telemetry.facts import TelemetryFactKind, TelemetryFilter
from waypoint.telemetry.ingest import TelemetryIngester
from waypoint.usage_dashboard import add_provider_usage, build_dashboard
from waypoint.usage_providers.service import UsageProviderService

pytestmark = pytest.mark.asyncio


class _FakeProvider:
    type = "lumid"

    def __init__(self, provider_id: str = "lumid", label: str = "Lumid") -> None:
        self.id = provider_id
        self.label = label
        self.refresh_interval_seconds = 300
        self.refresh_calls = 0
        self._snapshot = _snapshot(provider_id)

    def load_durable(self) -> None:
        return None

    async def refresh(self, *, force: bool) -> ProviderRefreshResult:
        self.refresh_calls += 1
        return ProviderRefreshResult(
            provider_id=self.id, ok_count=1, last_success_at=datetime.now(UTC)
        )

    def buckets(self) -> list[ProviderUsageSnapshot]:
        return [self._snapshot]

    def status(self) -> ProviderUsageStatus:
        return ProviderUsageStatus(
            provider_id=self.id,
            provider_type=self.type,
            provider_label=self.label,
            enabled=True,
            last_success_at=datetime.now(UTC),
        )

    async def aclose(self) -> None:
        return None


def _snapshot(
    provider_id: str = "lumid", email: str = "a@x.com"
) -> ProviderUsageSnapshot:
    now = datetime.now(UTC)
    return ProviderUsageSnapshot(
        provider_id=provider_id,
        provider_type="lumid",
        account_key=f"hmac:v1:{email}",
        account_label=email,
        snapshot=ProviderRateLimitUsage(
            source_id="lumid",
            updated_at=now,
            windows=[
                UsageWindow(
                    id="lumid-five-hour",
                    label="5h",
                    used_percent=61.9,
                    used_tokens=1_240_000,
                    limit_tokens=2_000_000,
                ),
                UsageWindow(
                    id="lumid-seven-day",
                    label="7d",
                    used_percent=6.2,
                    used_tokens=1_240_000,
                    limit_tokens=20_000_000,
                ),
            ],
        ),
        observed_at=now,
        last_success_at=now,
    )


def _session_bucket_source() -> list[SessionRecord]:
    now = datetime.now(UTC)
    session = SessionRecord(
        id="sess-1",
        backend="claude_code",
        source="managed",
        title="sess-1",
        cwd="~/",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/sess-1.raw",
        structured_log_path="/tmp/sess-1.json",
        rate_limit_usage=SessionRateLimitUsage(
            source="claude_code",
            updated_at=now,
            windows=[UsageWindow(id="5h", label="5h", used_percent=10.0)],
        ),
        verified_account_key="claude_code:org-1",
        verified_account_label="Org One",
    )
    return [session]


class _StubRegistry:
    def has_backend(self, backend_id: str) -> bool:
        return True

    def get(self, backend_id: str) -> object:
        return object()


async def test_dashboard_merges_session_and_provider_buckets() -> None:
    service = UsageProviderService([_FakeProvider()])
    dashboard = add_provider_usage(
        build_dashboard(_session_bucket_source(), _StubRegistry()), service
    )
    origins = [b.origin for b in dashboard.buckets]
    assert "session" in origins
    assert "provider" in origins
    # Provider buckets sort after session buckets.
    assert origins.index("session") < origins.index("provider")
    provider_bucket = next(b for b in dashboard.buckets if b.origin == "provider")
    assert provider_bucket.session_ids == []
    assert provider_bucket.provider_label == "Lumid"
    assert provider_bucket.account_label == "a@x.com"
    assert len(dashboard.providers) == 1
    assert dashboard.providers[0].provider_id == "lumid"


async def test_dashboard_without_provider_service_is_unchanged() -> None:
    dashboard = add_provider_usage(
        build_dashboard(_session_bucket_source(), _StubRegistry()), None
    )
    assert all(b.origin == "session" for b in dashboard.buckets)
    assert dashboard.providers == []


async def test_dashboard_excludes_provider_origin_session_projection() -> None:
    # A session displaying a provider projection must not create a second
    # (session-origin) bucket for that account, and must not raise on the
    # provider-type source that is not a valid BackendId.
    now = datetime.now(UTC)
    session = SessionRecord(
        id="sess-proj",
        backend="codex",
        source="managed",
        title="sess-proj",
        cwd="~/",
        status=SessionStatus.RUNNING,
        created_at=now,
        updated_at=now,
        last_event_at=now,
        raw_log_path="/tmp/p.raw",
        structured_log_path="/tmp/p.json",
        usage_limit_source="usage_provider",
        usage_provider_id="lumid",
        usage_provider_account_key="hmac:v1:a@x.com",
        rate_limit_usage=SessionRateLimitUsage(
            origin="usage_provider",
            source="lumid",
            source_label="Lumid — a@x.com",
            updated_at=now,
            windows=[UsageWindow(id="5h", label="5h", used_percent=61.9)],
        ),
    )
    dashboard = build_dashboard([session], _StubRegistry())
    assert dashboard.buckets == []


async def test_provider_status_visible_without_bucket() -> None:
    class _NoBucketProvider(_FakeProvider):
        def buckets(self) -> list[ProviderUsageSnapshot]:
            return []

    service = UsageProviderService([_NoBucketProvider()])
    dashboard = add_provider_usage(build_dashboard([], _StubRegistry()), service)
    assert dashboard.buckets == []
    assert len(dashboard.providers) == 1  # health without an account


async def test_refresh_all_coalesces_and_isolates() -> None:
    good = _FakeProvider("good")

    class _Boom(_FakeProvider):
        async def refresh(self, *, force: bool) -> ProviderRefreshResult:
            raise RuntimeError("boom")

    service = UsageProviderService([good, _Boom("bad")])
    results = await service.refresh_all(force=True)
    # The failing provider is isolated; the good one still returns a result.
    assert [r.provider_id for r in results] == ["good"]


async def test_options_lists_enabled_provider_accounts() -> None:
    service = UsageProviderService([_FakeProvider()])
    options = service.options()
    assert [o.id for o in options] == ["lumid"]
    assert options[0].type == "lumid"
    assert [a.account_label for a in options[0].accounts] == ["a@x.com"]
    assert options[0].status.enabled is True


async def test_options_lists_provider_with_no_accounts() -> None:
    class _NoBucketProvider(_FakeProvider):
        def buckets(self) -> list[ProviderUsageSnapshot]:
            return []

    service = UsageProviderService([_NoBucketProvider()])
    options = service.options()
    assert options[0].accounts == []


async def test_snapshot_and_status_lookup() -> None:
    service = UsageProviderService([_FakeProvider()])
    key = _snapshot().account_key
    assert service.snapshot("lumid", key) is not None
    assert service.snapshot("lumid", "hmac:v1:missing") is None
    assert service.snapshot("nope", key) is None
    assert service.provider_status("lumid") is not None
    assert service.provider_status("nope") is None


async def test_refresh_one_targets_single_provider() -> None:
    a = _FakeProvider("a")
    b = _FakeProvider("b")
    service = UsageProviderService([a, b])
    result = await service.refresh_one("a", force=True)
    assert result is not None and result.provider_id == "a"
    assert a.refresh_calls == 1 and b.refresh_calls == 0
    assert await service.refresh_one("missing") is None


async def test_observer_fires_on_success_and_failure() -> None:
    seen: list[tuple[str, int]] = []

    async def observer(
        provider_id: str,
        buckets: list[ProviderUsageSnapshot],
        status: ProviderUsageStatus,
    ) -> None:
        seen.append((provider_id, len(buckets)))

    good = _FakeProvider("good")

    class _Boom(_FakeProvider):
        async def refresh(self, *, force: bool) -> ProviderRefreshResult:
            raise RuntimeError("boom")

    service = UsageProviderService([good, _Boom("bad")], observer=observer)
    await service.refresh_all(force=True)
    # The observer runs for both the successful and the failed provider (FR-8).
    assert {pid for pid, _ in seen} == {"good", "bad"}


async def test_a_provider_never_runs_two_observer_passes_at_once() -> None:
    # The observer yields between sessions, so two passes of one provider could
    # write an older reading over a newer one.
    observing = asyncio.Event()
    finish = asyncio.Event()
    passes: list[str] = []

    async def observer(
        provider_id: str,
        buckets: list[ProviderUsageSnapshot],
        status: ProviderUsageStatus,
    ) -> None:
        passes.append(provider_id)
        observing.set()
        await finish.wait()

    provider = _FakeProvider()
    service = UsageProviderService([provider], observer=observer)
    first = asyncio.create_task(service.refresh_one("lumid"))
    await observing.wait()
    second = asyncio.create_task(service.refresh_one("lumid"))
    await asyncio.sleep(0)
    finish.set()
    await asyncio.gather(first, second)

    assert passes == ["lumid"]
    assert provider.refresh_calls == 1


async def test_telemetry_hook_called_on_success(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "db.sqlite")
    ingester = TelemetryIngester(storage, _StubRegistry())
    service = UsageProviderService(
        [_FakeProvider()], telemetry_hook=ingester.ingest_provider_usage
    )
    await service.refresh_all(force=True)
    # Drain synchronously by invoking the private batch path is overkill; the
    # hook enqueues facts — flush by running the ingester's drain once.
    await ingester.start()
    await ingester.stop()
    rows = storage.telemetry.query_facts(
        TelemetryFactKind.LIMIT_SNAPSHOT, ALL_TIME_RANGE, TelemetryFilter()
    )
    assert rows
    assert all(row["session_attributable"] == 0 for row in rows)
    assert all(row["session_id"].startswith("provider:") for row in rows)
