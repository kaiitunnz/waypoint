"""What Codex and OpenCode read as their input box, on screens captured from the
real programs (Codex 0.100.0, 0.140.0 and 0.177-0.180, OpenCode 2.4.1)."""

import asyncio

import pytest

from pane_input_harness import FIXTURES, FakePane
from waypoint.backends.base import InputBox, PaneView
from waypoint.backends.codex.plugin import CodexPlugin
from waypoint.backends.opencode.plugin import OpenCodePlugin
from waypoint.backends.pane_text import cell_text, pane_cells
from waypoint.backends.tmux.adapter import TmuxAdapter

MESSAGE_BOXES = [
    "codex_empty",
    "codex_empty_0_140",
    "codex_empty_0_100",
    "codex_typed",
    "codex_two_lines",
    "codex_quoted_prompt",
    "codex_attachment",
    "codex_large_paste",
    "codex_tall_box",
    "codex_narrow",
    "codex_working",
    "codex_resumed",
    "codex_slash_menu",
    "codex_file_popup",
    "opencode_empty",
    "opencode_typed",
    "opencode_two_lines",
    "opencode_attachment",
    "opencode_tall_box",
    "opencode_narrow",
    "opencode_working",
    "opencode_resumed",
    "opencode_terminal_theme",
    "opencode_slash_menu",
    "opencode_file_popup",
]

SHELL_BOXES = ["codex_shell_mode", "opencode_shell_mode"]

NOT_A_BOX = [
    "codex_launching",
    "codex_approval_command",
    "codex_approval_command_0_100",
    "codex_approval_patch",
    "codex_approval_narrow",
    "codex_question",
    "codex_question_notes",
    "codex_question_notes_0_140",
    "codex_update_popup",
    "codex_trust_prompt",
    "codex_sign_in",
    "codex_model_picker",
    "codex_permissions_picker",
    "codex_resume_picker",
    "codex_review_picker",
    "codex_review_instructions",
    "codex_rename",
    "codex_rename_0_140",
    "opencode_permission_shell",
    "opencode_permission_always",
    "opencode_permission_write",
    "opencode_permission_narrow",
    "opencode_permission_subagent",
    "opencode_reject_reason",
    "opencode_question",
    "opencode_question_own_answer",
    "opencode_command_palette",
    "opencode_model_picker",
    "opencode_rename",
    # Dialogs drawn over the box in a short pane.
    "opencode_rename_over_box",
    "opencode_palette_over_box",
]


def view_of(name: str) -> PaneView:
    adapter = TmuxAdapter()
    adapter._run = FakePane(name).run  # type: ignore[method-assign]
    return asyncio.run(adapter.pane_view("%1"))


def read(name: str) -> InputBox | None:
    plugin = CodexPlugin() if name.startswith("codex") else OpenCodePlugin()
    return plugin.pane_input_box(view_of(name))


@pytest.mark.parametrize("name", MESSAGE_BOXES)
def test_a_message_box_is_read(name: str) -> None:
    assert read(name) is InputBox.MESSAGE


@pytest.mark.parametrize("name", SHELL_BOXES)
def test_a_box_in_shell_mode_is_told_apart(name: str) -> None:
    assert read(name) is InputBox.SHELL


@pytest.mark.parametrize("name", NOT_A_BOX)
def test_anything_else_is_not_a_box(name: str) -> None:
    assert read(name) is None


def test_every_captured_screen_is_listed() -> None:
    listed = {*MESSAGE_BOXES, *SHELL_BOXES, *NOT_A_BOX}
    assert {path.stem for path in FIXTURES.glob("*.txt")} == listed


def test_cells_count_terminal_columns_and_carry_attributes_over_rows() -> None:
    first, second = pane_cells(
        ["\x1b[1;48;5;236m字e\u0301", "a\x1b[22m\x1b[49mb\x1b]8;;x\x1b\\c"]
    )
    assert cell_text(first) == "字e"
    assert len(first) == 3
    assert all(cell.bold and cell.background == (48, 5, 236) for cell in first)
    assert second[0].bold and second[0].background == (48, 5, 236)
    assert not second[1].bold and second[1].background == ()
    assert cell_text(second) == "abc"
