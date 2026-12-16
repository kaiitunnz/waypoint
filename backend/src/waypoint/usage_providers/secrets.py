"""In-memory store for configured usage-provider credential variables.

At startup the runtime removes each configured ``token_env`` from ``os.environ``
and holds its value here for the providers. Local terminal launches also unset
the captured names, since a long-lived tmux server keeps an environment from
before capture.
"""

import os
from collections.abc import Mapping

from waypoint.settings import Settings


class UsageProviderSecrets:
    """The configured token environment variable names and their captured values."""

    def __init__(self, names: tuple[str, ...], values: Mapping[str, str]) -> None:
        self._names = names
        self._values = dict(values)

    @classmethod
    def capture(cls, settings: Settings) -> "UsageProviderSecrets":
        names = settings.usage_provider_token_envs()
        values: dict[str, str] = {}
        for name in names:
            value = os.environ.pop(name, None)
            if value is not None:
                values[name] = value
        return cls(tuple(names), values)

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def get(self, name: str) -> str:
        """The captured value of ``name``, or an empty string when it was unset."""
        return self._values.get(name, "")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(<redacted>)"
