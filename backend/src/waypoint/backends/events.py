import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from waypoint.schemas import EventKind, SessionStatus


class ItemPayload(BaseModel):
    item_id: str | None = None
    item_type: str | None = None
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    tool_use_id: str | None = None
    payload: dict[str, Any] | None = None


class ApprovalPayload(BaseModel):
    approval_id: str
    tool_name: str | None = None
    tool_input: dict[str, Any] | None = None
    decisions: list[str] = Field(default_factory=lambda: ["approve", "decline"])


class EventEnvelope(BaseModel):
    """Canonical normalized event shape every plugin emits.

    Step 9 of the refactor moves all per-plugin normalization into
    `to_envelope(raw)` functions and persists `metadata.version=1`. Until
    then the envelope is opt-in; runtime keeps reading the raw `metadata`
    dict for back-compat.
    """

    kind: EventKind
    text: str
    status: SessionStatus | None = None
    item: ItemPayload | None = None
    approval: ApprovalPayload | None = None
    metadata_version: Literal[1] = 1
    extra: dict[str, Any] = Field(default_factory=dict)


InteractionKind = Literal["approval", "question", "plan_approval"]


class InteractionChoice(BaseModel):
    label: str
    description: str | None = None


class InteractionEnvelope(BaseModel):
    """Backend-neutral description of a human-actionable session interaction.

    A backend attaches this to an event's ``metadata["interaction"]`` at the
    point the event makes a session actionable (a tool/plan approval or an
    ``AskUserQuestion``). It is the *only* shape the notification center reads,
    so protocol-specific parsing stays inside ``backends/<id>/`` — the runtime
    and notification path never branch on backend id or raw provider payloads.
    """

    version: Literal[1] = 1
    kind: InteractionKind
    # Provider-stable id for the request, so replays/retries dedupe.
    request_id: str
    title: str
    body: str | None = None
    choices: list[InteractionChoice] = Field(default_factory=list)
    plan_item_id: str | None = None

    def to_metadata(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


INTERACTION_METADATA_KEY = "interaction"


def question_interaction(
    request_id: str, questions: Any, *, title: str = "Answer question"
) -> InteractionEnvelope | None:
    """Build a ``question`` interaction from an ``AskUserQuestion`` tool input.

    ``questions`` is the canonical ``[{question, header?, options: [{label,
    description?}]}]`` list every backend normalizes to. Returns ``None`` when
    it is empty or malformed so the caller emits no interaction.
    """
    if not isinstance(questions, list) or not questions:
        return None
    lines: list[str] = []
    choices: list[InteractionChoice] = []
    resolved_title: str | None = None
    for entry in questions:
        if not isinstance(entry, dict):
            continue
        prompt = entry.get("question") or entry.get("header")
        if isinstance(prompt, str) and prompt:
            if resolved_title is None:
                resolved_title = prompt
            lines.append(prompt)
        for option in entry.get("options") or []:
            if not isinstance(option, dict):
                continue
            label = option.get("label")
            if not isinstance(label, str) or not label:
                continue
            description = option.get("description")
            choices.append(
                InteractionChoice(
                    label=label,
                    description=description if isinstance(description, str) else None,
                )
            )
    body = "\n".join(lines) or None
    return InteractionEnvelope(
        kind="question",
        request_id=request_id,
        title=resolved_title or title,
        body=body,
        choices=choices,
    )


# How the transcript's Important view treats a system note. ``detail`` keeps a
# lifecycle note out of it (All events still shows it); ``important`` keeps a
# note in it regardless of its text. Unset leaves the frontend's own rules.
VISIBILITY_METADATA_KEY = "visibility"
DETAIL_VISIBILITY = "detail"
IMPORTANT_VISIBILITY = "important"


def mark_detail(metadata: dict[str, Any]) -> dict[str, Any]:
    metadata[VISIBILITY_METADATA_KEY] = DETAIL_VISIBILITY
    return metadata


def mark_important(metadata: dict[str, Any]) -> dict[str, Any]:
    metadata[VISIBILITY_METADATA_KEY] = IMPORTANT_VISIBILITY
    return metadata


# A one-line description of a tool call, on its tool_call and approval_request
# events. Backticks mark the machine strings in it.
SUMMARY_METADATA_KEY = "summary"


def set_summary(metadata: dict[str, Any], summary: Any) -> dict[str, Any]:
    """Attach a call's summary as one line, or no key without one."""
    if isinstance(summary, str) and (
        text := " ".join(filter(None, map(str.strip, summary.splitlines())))
    ):
        metadata[SUMMARY_METADATA_KEY] = text
    return metadata


def description_input(
    name: Any, tool_input: Any, described: frozenset[str]
) -> str | None:
    """The ``description`` input of a call to one of the ``described`` tools,
    those whose ``description`` is the agent's account of the call."""
    if name not in described or not isinstance(tool_input, dict):
        return None
    description = tool_input.get("description")
    return description if isinstance(description, str) else None


# The tool name of a shell command the human ran in the session. It is the one
# marker of a human's command: a ``tool_call`` and ``tool_result`` pair keyed by
# ``item_id``, built by ``user_shell_call`` and ``user_shell_result`` for every
# agent, so no consumer treats it as the agent's own tool call.
USER_SHELL_TOOL = "UserShell"
_USER_SHELL_ITEM_TYPE = "user_shell"
# On the ``!command`` message recorded when the human runs a command from
# Waypoint: it stands in for the command until the agent's call shows it.
USER_SHELL_SENT_KEY = "user_shell"
# On the message of a command another session sent: that session and its title.
USER_SHELL_SENDER_KEY = "sender_session_id"
USER_SHELL_SENDER_TITLE_KEY = "sender_title"
# On the note of a command that did not run: the sequence of its message.
USER_SHELL_REFUSED_KEY = "user_shell_refused"
# On the note of a command that was sent but whose output the agent's stream does
# not show: the sequence of its message.
USER_SHELL_UNSEEN_KEY = "user_shell_unseen"


def user_shell_call(
    item_id: str, command: str, method: str, *, cwd: str | None = None
) -> tuple[str, dict[str, Any]]:
    """The text and metadata of the call event of a human's shell command."""
    tool_input: dict[str, Any] = {"command": command}
    if cwd:
        tool_input["cwd"] = cwd
    return f"$ {command}", {
        "method": method,
        "item_id": item_id,
        "tool_use_id": item_id,
        "item_type": _USER_SHELL_ITEM_TYPE,
        "tool_name": USER_SHELL_TOOL,
        "tool_input": tool_input,
    }


def user_shell_result(
    item_id: str,
    output: str,
    method: str,
    *,
    ended: bool,
    is_error: bool | None = None,
    exit_code: int | None = None,
    duration_ms: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """The text (the output alone) and metadata of the result event of a human's
    shell command. ``ended`` is false for a piece of the output of a command that
    is still running, as Codex streams it; a result with ``ended`` closes the
    command. ``is_error`` and ``exit_code`` are absent where the agent reports no
    outcome (Claude's terminal gives none)."""
    metadata: dict[str, Any] = {
        "method": method,
        "item_id": item_id,
        "tool_use_id": item_id,
        "item_type": _USER_SHELL_ITEM_TYPE,
        "tool_name": USER_SHELL_TOOL,
    }
    if ended:
        metadata["ended"] = True
    if is_error is not None:
        metadata["is_error"] = is_error
    if exit_code is not None:
        metadata["exit_code"] = exit_code
    if duration_ms is not None:
        metadata["duration_ms"] = duration_ms
    return output, metadata


# Claude Code's ``SendUserFile``, the tool name the apps draw as sent files.
SENT_FILES_TOOL = "SendUserFile"
# ``metadata["method"]`` of the event for one ``post-files`` command. No tool ran,
# so it is not counted as a tool call.
POSTED_FILES_METHOD = "waypoint.posted_files"


def posted_files_event(
    item_id: str, filenames: list[str], caption: str | None
) -> tuple[str, dict[str, Any]]:
    """The text and metadata of the event for one post of ``filenames``."""
    tool_input: dict[str, Any] = {"files": filenames}
    if caption:
        tool_input["caption"] = caption
    return f"{SENT_FILES_TOOL}\n{json.dumps(tool_input, indent=2)}", {
        "method": POSTED_FILES_METHOD,
        "item_id": item_id,
        "tool_use_id": item_id,
        "tool_name": SENT_FILES_TOOL,
        "payload": {
            "type": "tool_use",
            "id": item_id,
            "name": SENT_FILES_TOOL,
            "input": tool_input,
        },
    }
