"""The collaboration-mode instructions Codex is sent are the vendored texts, whole."""

import pytest

from waypoint.backends.codex.permission_modes import (
    codex_mode_developer_instructions,
)


@pytest.mark.parametrize(
    "mode,heading",
    [
        ("default", "# Collaboration Mode: Default"),
        ("plan", "# Plan Mode (Conversational)"),
    ],
)
def test_mode_instructions_are_the_template_with_no_placeholder(
    mode: str, heading: str
) -> None:
    instructions = codex_mode_developer_instructions(mode)

    assert instructions.startswith(heading)
    assert "{{" not in instructions
