"""In-memory capture of configured usage-provider credential variables.

At startup the runtime takes the value of every configured entry's ``token_env``
out of ``os.environ`` and holds it here for the providers. Agent sessions
inherit neither the value nor its presence through the backend process. A
long-lived tmux server may still carry an environment from before capture, so
local terminal launches unset the captured names in their command prefix.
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
        names: list[str] = []
        for entry in settings.usage_providers:
            if entry.token_env not in names:
                names.append(entry.token_env)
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
