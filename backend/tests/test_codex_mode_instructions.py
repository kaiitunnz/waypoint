"""Codex is sent the vendored collaboration-mode instructions."""

from pathlib import Path

import pytest

from waypoint.backends.codex import permission_modes

_TEMPLATES = Path(permission_modes.__file__).parent / "collaboration_mode_templates"


@pytest.mark.parametrize("mode", ["default", "plan"])
def test_mode_instructions_are_the_vendored_template(mode: str) -> None:
    instructions = permission_modes.codex_mode_developer_instructions(mode)

    assert instructions == (_TEMPLATES / f"{mode}.md").read_text(encoding="utf-8")
    assert "{{" not in instructions
