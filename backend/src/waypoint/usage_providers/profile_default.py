"""The usage limit source an account profile's ``usage_provider`` defaults to.

A default applies only while the provider reports exactly one account.
"""

from waypoint.schemas import (
    PLUGIN_USAGE_SELECTION,
    ProfileCheck,
    ProviderUsageSnapshot,
    UsageSelection,
)
from waypoint.usage_providers.service import UsageProviderService


def _accounts(
    service: UsageProviderService | None, provider_id: str
) -> list[ProviderUsageSnapshot]:
    return [] if service is None else service.provider_buckets(provider_id)


def default_selection(
    service: UsageProviderService | None, provider_id: str | None
) -> UsageSelection | None:
    """The source a new session starts on, or ``None`` where no default applies."""
    if provider_id is None:
        return None
    match _accounts(service, provider_id):
        case [account]:
            return UsageSelection("usage_provider", provider_id, account.account_key)
        case _:
            return None


def after_profile_switch(
    service: UsageProviderService | None,
    current: UsageSelection,
    left: str | None,
    joined: str | None,
) -> UsageSelection:
    """The source a session ends on when it moves from a profile naming ``left``
    to one naming ``joined`` and none is chosen: the new default, else the plugin
    source if it is still on the old one, else its own."""
    if (default := default_selection(service, joined)) is not None:
        return default
    # With several accounts no default applies, so one of them was chosen.
    if (
        left is not None
        and current.source == "usage_provider"
        and current.provider_id == left
        and len(_accounts(service, left)) <= 1
    ):
        return PLUGIN_USAGE_SELECTION
    return current


def default_check(
    service: UsageProviderService | None, provider_id: str
) -> ProfileCheck:
    """Whether a profile's default usage source applies, and why not."""
    accounts = (
        None
        if service is None or service.provider_status(provider_id) is None
        else len(service.provider_buckets(provider_id))
    )
    match accounts:
        case None:
            detail = (
                f"usage provider {provider_id!r} is disabled, so new sessions "
                "use the agent's own readout"
            )
        case 0:
            detail = (
                f"usage provider {provider_id!r} reports no account, so new "
                "sessions use the agent's own readout until it does"
            )
        case 1:
            detail = f"new sessions read limits from {provider_id!r}"
        case _:
            detail = (
                f"usage provider {provider_id!r} reports {accounts} accounts; the "
                "default applies only when it reports exactly one"
            )
    return ProfileCheck(
        name="usage_provider", ok=accounts is None or accounts < 2, detail=detail
    )
