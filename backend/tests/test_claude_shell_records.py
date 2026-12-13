"""A Claude terminal's ``!`` commands: the transcript records of a command and of
its output become the human's ``UserShell`` pair, live and in history import."""

from typing import Any

from waypoint.backends.claude_code.history import convert_transcript_records
from waypoint.backends.claude_tty.normalize import TranscriptNormalizer, typed_prompt
from waypoint.backends.events import USER_SHELL_TOOL
from waypoint.schemas import EventKind


def _input(command: str, uuid: str = "u1") -> dict[str, Any]:
    return {
        "type": "user",
        "uuid": uuid,
        "parentUuid": "p0",
        "timestamp": "2026-12-13T09:29:58.261Z",
        "message": {"role": "user", "content": f"<bash-input>{command}</bash-input>"},
    }


def _output(
    stdout: str, stderr: str, parent: str | None = "u1", uuid: str = "u2"
) -> dict[str, Any]:
    return {
        "type": "user",
        "uuid": uuid,
        "parentUuid": parent,
        "timestamp": "2026-12-13T09:30:02.529Z",
        "turnOrigin": "human",
        "message": {
            "role": "user",
            "content": f"<bash-stdout>{stdout}</bash-stdout>"
            f"<bash-stderr>{stderr}</bash-stderr>",
        },
    }


def _live(*records: dict[str, Any]) -> list[Any]:
    normalizer = TranscriptNormalizer()
    return [event for record in records for event in normalizer.process_record(record)]


def test_a_command_and_its_output_are_one_pair_of_the_humans() -> None:
    call, result = _live(_input("echo hi"), _output("hi\n", ""))

    assert (call.kind, call.text) == (EventKind.TOOL_CALL, "$ echo hi")
    assert call.metadata["tool_name"] == USER_SHELL_TOOL
    assert call.metadata["item_id"] == "u1"
    assert call.metadata["tool_input"] == {"command": "echo hi"}
    assert (result.kind, result.text) == (EventKind.TOOL_RESULT, "hi\n")
    assert result.metadata["item_id"] == "u1"
    # The record ends the command and says nothing of its outcome.
    assert result.metadata["ended"] is True
    assert "is_error" not in result.metadata
    # A command moves no status: the model's reply to it does.
    assert call.status is None and result.status is None
    assert "status" not in call.metadata and "status" not in result.metadata


def test_a_command_of_several_lines_is_one_command() -> None:
    command = "echo one\necho two"
    call, result = _live(_input(command), _output("one\ntwo\n", ""))
    assert call.kind == EventKind.TOOL_CALL
    assert call.metadata["tool_input"] == {"command": command}
    assert call.text == f"$ {command}"
    assert (result.kind, result.text) == (EventKind.TOOL_RESULT, "one\ntwo\n")


def test_stderr_is_shown_with_the_output_and_marks_no_failure() -> None:
    # The records carry no exit status, so nothing is inferred from stderr.
    _, result = _live(_input("make"), _output("built\n", "warning\n"))
    assert result.text == "built\nwarning\n"
    assert "is_error" not in result.metadata
    assert "exit_code" not in result.metadata

    _, only_stderr = _live(_input("false"), _output("", "out1\nerr1\n"))
    assert only_stderr.text == "out1\nerr1\n"
    assert "is_error" not in only_stderr.metadata

    _, silent = _live(_input("true"), _output("", ""))
    assert silent.text == ""


def test_output_without_a_final_newline_is_not_run_into_stderr() -> None:
    _, result = _live(_input("x"), _output("a", "b"))
    assert result.text == "a\nb"


def test_the_output_pairs_with_the_command_it_follows_by_parent() -> None:
    first, second, out_second, out_first = _live(
        _input("one", "c1"),
        _input("two", "c2"),
        _output("2\n", "", parent="c2", uuid="o2"),
        _output("1\n", "", parent="c1", uuid="o1"),
    )
    assert out_second.metadata["item_id"] == "c2"
    assert out_first.metadata["item_id"] == "c1"


def test_an_output_with_no_command_to_pair_keeps_its_parent_id() -> None:
    # A tailer that restarted between the two records.
    (result,) = _live(_output("hi\n", "", parent="c1"))
    assert result.kind == EventKind.TOOL_RESULT
    assert result.metadata["item_id"] == "c1"


def test_a_queued_command_surfaces_when_the_tui_runs_it() -> None:
    enqueue = {"type": "queue-operation", "operation": "enqueue", "content": "ls"}
    dequeue = {"type": "queue-operation", "operation": "dequeue"}
    assert _live(enqueue, dequeue) == []

    call, result = _live(_input("ls", "c1"), _output("a\n", "", parent="c1"))
    assert call.text == "$ ls"
    assert result.text == "a\n"


def test_the_typed_line_still_names_the_command_for_the_held_queue() -> None:
    prompt = typed_prompt(_input("echo hi"))
    assert prompt is not None
    assert prompt.text == "!echo hi"
    assert typed_prompt(_output("hi\n", "")) is None


def test_history_import_shows_each_command_once_as_the_live_path_does() -> None:
    records = [_input("echo hi", "c1"), _output("hi\n", "", parent="c1")]
    live = _live(*records)

    imported = convert_transcript_records("s1", records)

    # No raw ``<bash-input>`` bubble: the pair only.
    assert [event.kind for event in imported] == [
        EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT,
    ]
    for event, normalized in zip(imported, live, strict=True):
        assert event.text == normalized.text
        assert event.metadata == normalized.metadata
