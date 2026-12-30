"""Waypoint's own secrets, and the tokens it is configured with.

The runtime takes them out of ``os.environ`` at startup, so nothing it starts
inherits them, and hands them to what needs one. A tmux server that was already
running keeps its own environment, so pane launches also unset the names.

This stops inheritance only: a session runs as the same user, and can read the
files the values came from and the backend's initial environment.
"""

import os
from collections.abc import Mapping
from typing import Self

from waypoint.settings import Settings

# The password Waypoint signs people in with.
PASSWORD_ENV = "WAYPOINT_PASSWORD"
# A token the CLI takes in place of signing in.
TOKEN_ENV = "WAYPOINT_TOKEN"
# Documented names for Waypoint's own use of ``.env``, taken even where nothing
# is configured to read them. ``OPENCODE_API_KEY`` is not one, as OpenCode signs
# in with it.
DOCUMENTED_SECRET_ENVS = (
    "WAYPOINT_TELEGRAM_BOT_TOKEN",
    "LUMID_TOKENS",
    "TS_AUTHKEY",
)


class Credentials:
    """The credential variable names and their captured values."""

    def __init__(self, names: tuple[str, ...], values: Mapping[str, str]) -> None:
        self._names = names
        self._values = values

    @classmethod
    def capture(cls, settings: Settings) -> Self:
        names = tuple(
            dict.fromkeys(
                [
                    PASSWORD_ENV,
                    TOKEN_ENV,
                    *DOCUMENTED_SECRET_ENVS,
                    *settings.notification_token_envs(),
                    *settings.usage_provider_token_envs(),
                ]
            )
        )
        values = {
            name: value
            for name in names
            if (value := os.environ.pop(name, None)) is not None
        }
        return cls(names, values)

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def get(self, name: str) -> str:
        """The captured value of ``name``, or an empty string when it was unset."""
        return self._values.get(name, "")
