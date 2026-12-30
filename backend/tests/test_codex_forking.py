"""Which Codex binaries fork part of a thread, and what is read from one."""

import json
from pathlib import Path

import pytest

from waypoint.backends.codex import forking


@pytest.mark.parametrize(
    ("reported", "takes"),
    [
        ((0, 143, 0), True),
        ((0, 180, 1), True),
        ((0, 142, 9), False),
        ((0, 136, 0), False),
        # A version that cannot be read is too old.
        (None, False),
    ],
)
@pytest.mark.asyncio
async def test_a_binary_forks_part_of_a_thread_from_0_143(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reported: tuple[int, ...] | None,
    takes: bool,
) -> None:
    binary = tmp_path / "codex"
    binary.write_text("")
    asked: list[list[str]] = []

    def ask(argv: list[str]) -> tuple[int, ...] | None:
        asked.append(argv)
        return reported

    monkeypatch.setattr(forking, "_ask_version", ask)
    versions = forking.CodexVersions()

    assert await versions.takes_a_cut(str(binary), None, None) is takes
    assert await versions.takes_a_cut(str(binary), None, None) is takes
    assert asked == [[str(binary)]]


def _rollout(tmp_path: Path, *messages: str) -> str:
    path = tmp_path / "rollout.jsonl"
    records = [{"type": "response_item", "payload": {"text": 'a "compacted" word'}}]
    records += [{"type": "compacted", "payload": {"message": m}} for m in messages]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return str(path)


def test_the_summary_is_the_last_compactions_without_its_handoff(
    tmp_path: Path,
) -> None:
    handoff = "You can use this to assist with your own analysis:"
    rollout = _rollout(tmp_path, f"{handoff}\nfirst", f"{handoff}\nsecond")

    assert forking.read_summary(rollout, None) == "second"


def test_a_rollout_that_cannot_be_read_has_no_summary(tmp_path: Path) -> None:
    assert forking.read_summary(str(tmp_path / "gone.jsonl"), None) is None
    assert forking.read_summary(_rollout(tmp_path), None) is None
