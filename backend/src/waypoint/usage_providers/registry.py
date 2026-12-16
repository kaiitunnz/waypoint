"""Config → provider-instance construction.

Maps each enabled ``usage_providers`` config entry to its :class:`UsageProvider`
implementation by config type. Adding a provider registers one mapping here; no
generic runtime/dashboard/telemetry change.
"""

from waypoint.settings import (
    LumidUsageProviderConfig,
    OpenCodeGoUsageProviderConfig,
    Settings,
)
from waypoint.usage_providers.base import UsageProviderBase
from waypoint.usage_providers.contracts import UsageProvider
from waypoint.usage_providers.lumid import LumidUsageProvider
from waypoint.usage_providers.opencode_go import OpenCodeGoUsageProvider
from waypoint.usage_providers.secrets import UsageProviderSecrets
from waypoint.usage_providers.store import UsageProviderStore

_PROVIDER_CLASSES: dict[
    type[LumidUsageProviderConfig] | type[OpenCodeGoUsageProviderConfig],
    type[UsageProviderBase],
] = {
    LumidUsageProviderConfig: LumidUsageProvider,
    OpenCodeGoUsageProviderConfig: OpenCodeGoUsageProvider,
}


def build_providers(
    settings: Settings,
    store: UsageProviderStore,
    http_timeout: float,
    secrets: UsageProviderSecrets,
) -> list[UsageProvider]:
    providers: list[UsageProvider] = []
    for config in settings.enabled_usage_providers():
        provider_class = _PROVIDER_CLASSES[type(config)]
        providers.append(
            provider_class(
                provider_id=config.id,
                label=config.label,
                token_env=config.token_env,
                token_source=secrets.get,
                store=store,
                http_timeout=http_timeout,
                refresh_interval_seconds=config.refresh_interval_seconds,
            )
        )
    return providers
