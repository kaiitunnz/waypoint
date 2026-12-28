"""Transcript-record → canonical-event normalization for the claude_tty (Emulated) transport.

The Claude TUI writes a JSONL transcript to
``~/.claude/projects/<dashed-cwd>/<session-id>.jsonl``.  Each record wraps the
same ``message`` object consumed by the claude_code normalizer, so
``iter_content_blocks`` / ``stringify_tool_result`` are reused directly.

Key invariants (all verified against real transcripts in Phase 0):

- Records are processed in arrival order; same-``message.id`` records are
  interleaved with ``user`` tool_result records and must NOT be merged.
- Usage is counted only on the first record for each ``message.id``; subsequent
  records carry an identical copy that would inflate totals 2–3.6× without the
  guard.
- A synthesized result (SYSTEM_NOTE, status=IDLE) is emitted when the last
  assistant record in a turn has a terminal ``stop_reason`` (anything other than
  ``tool_use``) and contains no ``tool_use`` blocks.
- An interrupted, cut-off or declined turn writes no terminal assistant record,
  so its interrupt marker emits the result. A marker answering Waypoint's own
  interrupt emits no note.
- A queued prompt's ``user`` record sets RUNNING. A ``queueTranscriptOnly``
  record, never sent to the model, sets no status, and neither does a record
  delivered while Waypoint's interrupt is unanswered: a turn cut before any
  output writes no marker to end it.
- ``thinking`` blocks stay hidden, except the TUI's progress updates (thinking
  with a narration signature), which surface as ``agent_output``.
- ``<task-notification>`` injected user turns (subagent/Agent completion,
  Monitor events and terminal state, background-command completion) are
  normalized into a standalone SYSTEM_NOTE task-notification event; context-window
  summaries beginning with "This session is being continued" are still dropped.
- A peer message (``<cross-session-message>``, ``<agent-message>``) surfaces once
  as a ``message`` task notification; its delivered ``user`` record sets RUNNING.
  A subagent hand-back's report goes on its agent task notification.
- A manual ``/compact`` produces only a ``compact_boundary`` system record and
  an injected continuation summary, with no terminal assistant record, so a
  synthesized result (SYSTEM_NOTE, status=IDLE) is emitted off the boundary to
  resolve the turn. Auto-compaction fires mid-turn and is left alone.
- A builtin local slash command (e.g. ``/compact`` with nothing to compact,
  ``/status``) prints a ``local_command`` system record and runs no model turn,
  so it too is resolved to IDLE off that record with its stdout as the note.
"""

import json
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from waypoint.backends.claude_code.normalize import (
    SEND_USER_FILE_TOOL,
    TASK_TOOL_NAMES,
    TaskListTracker,
    build_peer_message_metadata,
    build_task_notification_metadata,
    call_summary,
    claim_peer_message,
    classify_injected_user_turn,
    extract_created_task_id,
    format_task_snapshot,
    iter_content_blocks,
    parse_peer_message,
    parse_task_notification,
    progress_event_metadata,
    sent_user_file_paths,
    shell_input_command,
    shell_record_event,
    starts_with_peer_element,
    stringify_tool_result,
    task_notification_dedup_key,
    task_result_metadata,
    visible_progress_text,
)
from waypoint.backends.claude_code.threads import parse_iso_timestamp
from waypoint.backends.claude_code.turn_boundaries import (
    ExpectedInterrupt,
    InterruptOrigin,
    TurnAbortTracker,
    delivery_status,
    is_interrupt_marker,
    is_user_rejection,
    turn_end_metadata,
)
from waypoint.backends.diff_preview import (
    build_preview,
    files_from_claude_tool_result,
)
from waypoint.backends.events import set_summary
from waypoint.backends.pane_text import compact_as_typed, strip_whitespace
from waypoint.schemas import EventKind, SessionStatus

FILE_EDIT_TOOL_NAMES: frozenset[str] = frozenset({"Edit", "Write", "MultiEdit"})

# The Claude CLI stamps locally-fabricated (non-model) messages with this model
# id. It covers useful synthetic messages too (API-error notices, interrupted
# partials), so the marker alone is not a suppression signal — it only gates the
# exact placeholder string below.
SYNTHETIC_MODEL_ID = "<synthetic>"
# Placeholder text the CLI substitutes for an empty assistant turn injected on a
# `--resume` relaunch (settings-change restart, reconnect, or compaction). It is
# a fixed CLI constant, and a synthetic message carrying exactly this text is
# always the phantom — an interrupted partial or error notice has other text.
RESUME_NOOP_TEXT = "No response requested."


class NormalizedEvent:
    __slots__ = ("kind", "text", "metadata", "status")

    def __init__(
        self,
        kind: EventKind,
        text: str,
        metadata: dict[str, Any],
        status: SessionStatus | None,
    ) -> None:
        self.kind = kind
        self.text = text
        self.metadata = metadata
        self.status = status


class TranscriptNormalizer:
    """Stateful normalizer for a single session's JSONL transcript stream.

    Instantiate one per session and feed records in arrival order via
    ``process_record``.  Usage deduplication state is accumulated across calls.
    """

    def __init__(self, *, capture_enabled: bool = True) -> None:
        # Operator switch (``task_output_capture_enabled``) for keeping task
        # output as session attachments.
        self._capture_enabled = capture_enabled
        self._seen_message_ids: set[str] = set()
        # Content keys of task notifications already surfaced. The CLI persists one
        # notification as both a ``queue-operation`` enqueue and (when flushed at an
        # idle boundary) a ``user`` turn; both are surfaced through here, so this
        # keeps the note from posting twice.
        self._seen_task_notification_keys: set[str] = set()
        # Report bodies of subagent hand-backs, keyed by sender id, awaiting the
        # matching "Agent … finished" task notification (which arrives just after
        # and whose task-id is the sender id). The report has no other home — the
        # task notification's own result only says "delivered as a message".
        self._pending_handback_bodies: dict[str, str] = {}
        self._queued_peer_messages: Counter[str] = Counter()
        self._task_tracker: TaskListTracker = TaskListTracker()
        self._pending_task_creates: dict[str, dict[str, Any]] = {}
        self._suppressed_result_tool_use_ids: set[str] = set()
        self._task_card_item_id: str | None = None
        # Message ids that have already emitted a synthesized "turn complete"
        # note. A turn's content can arrive as several same-id records (e.g. a
        # thinking record then a text record, both stamped end_turn); the note
        # must fire once, not once per record.
        self._result_emitted_ids: set[str] = set()
        # tool_use ids of surfaced AskUserQuestion cards, so the "user rejected"
        # result Waypoint's Esc-dismissal produces can be swallowed and the card
        # stays answerable. A non-rejection failure result for the id surfaces
        # instead.
        self._dismissed_question_ids: set[str] = set()
        # tool_use ids of file-edit calls, so the matching tool_result record
        # (which carries the applied diff in its toolUseResult) can attach a
        # diff preview. The TUI records the change on the result, not the call.
        self._file_edit_tool_use_ids: set[str] = set()
        self._abort = TurnAbortTracker()
        self.expected_interrupt = ExpectedInterrupt()

    def process_record(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        rec_type = record.get("type")
        if rec_type == "assistant":
            return self._process_assistant(record)
        if rec_type == "user":
            return self._process_user(record)
        if rec_type == "system":
            return self._process_system(record)
        if rec_type == "queue-operation":
            return self._process_queue_operation(record)
        # Allowlist dispatch: undocumented TUI record types (e.g. the ``pr-link``
        # type seen in real transcripts) are dropped rather than mis-rendered.
        return []

    def _process_system(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        subtype = record.get("subtype")
        if subtype == "compact_boundary":
            return self._compact_boundary_event(record)
        if subtype == "local_command":
            return self._local_command_event(record)
        return []

    def _compact_boundary_event(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        # A manual /compact is a turn whose only output is the compaction
        # boundary and an injected continuation summary, both otherwise dropped.
        # Without a terminal assistant record the session never resolves, so
        # synthesize the result note here. Auto-compaction fires mid-turn and the
        # surrounding turn ends with its own end_turn, so it needs no note.
        meta: dict[str, Any] = record.get("compactMetadata") or {}
        if meta.get("trigger") != "manual":
            return []
        pre_tokens = meta.get("preTokens")
        text = (
            f"Context compacted · {pre_tokens} tokens"
            if pre_tokens
            else "Context compacted"
        )
        return [self._result_note(text, "compact")]

    def _local_command_event(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        # A builtin slash command that runs locally (e.g. /compact when there is
        # nothing to compact, /status) prints to stdout and returns without a
        # model turn. handle_input already flipped the session to RUNNING on
        # send, and nothing else follows, so resolve it here and surface the
        # command's output as the note. Commands that DO run a turn expand into
        # a user prompt rather than emitting this subtype, so resolving to idle
        # here is safe; a stray case would self-correct on the next assistant
        # record (which re-asserts RUNNING).
        command = (record.get("commandRun") or {}).get("command")
        text = _strip_local_command_output(record.get("content")) or (
            "Context cleared" if command == "clear" else "Command complete"
        )
        return [self._result_note(text, "local_command")]

    def _result_note(self, text: str, stop_reason: str) -> NormalizedEvent:
        return NormalizedEvent(
            kind=EventKind.SYSTEM_NOTE,
            text=text,
            metadata=turn_end_metadata(stop_reason),
            status=SessionStatus.IDLE,
        )

    def _process_assistant(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        message: dict[str, Any] = record.get("message") or {}
        message_id = str(message.get("id") or "")
        usage: dict[str, Any] = message.get("usage") or {}
        stop_reason = str(message.get("stop_reason") or "")

        first_seen = message_id not in self._seen_message_ids
        if message_id:
            self._seen_message_ids.add(message_id)

        # Suppress the resume phantom (see RESUME_NOOP_TEXT); the result note
        # below still fires, so the turn resolves to idle even if no real turn
        # follows.
        is_synthetic = str(message.get("model") or "") == SYNTHETIC_MODEL_ID

        events: list[NormalizedEvent] = []
        blocks = iter_content_blocks(message.get("content"))
        has_tool_use = False
        had_text = False
        had_thinking = False

        for ordinal, block in enumerate(blocks):
            bt = block.get("type")
            if bt == "text":
                text = str(block.get("text") or "")
                if is_synthetic and text.strip() == RESUME_NOOP_TEXT:
                    continue
                if text:
                    had_text = True
                    events.append(
                        NormalizedEvent(
                            kind=EventKind.AGENT_OUTPUT,
                            text=text,
                            metadata={
                                "method": "assistant.text",
                                "item_id": message_id,
                                "payload": block,
                                "status": SessionStatus.RUNNING,
                            },
                            status=SessionStatus.RUNNING,
                        )
                    )
            elif bt == "tool_use":
                has_tool_use = True
                tool_use_id = str(block.get("id") or "")
                tool_name = str(block.get("name") or "tool")
                if tool_name == "AskUserQuestion":
                    # Every AskUserQuestion surfaces as an answerable card; the
                    # paired "user rejected" result Waypoint's Esc produces is
                    # suppressed in _process_user.
                    if tool_use_id:
                        self._dismissed_question_ids.add(tool_use_id)
                    events.append(
                        NormalizedEvent(
                            kind=EventKind.TOOL_CALL,
                            text=f"{tool_name}\n"
                            f"{json.dumps(block.get('input') or {}, indent=2)}",
                            metadata={
                                "method": "assistant.tool_use",
                                "item_id": tool_use_id,
                                "tool_name": tool_name,
                                "tool_use_id": tool_use_id,
                                "payload": block,
                                "status": SessionStatus.WAITING_INPUT,
                            },
                            status=SessionStatus.WAITING_INPUT,
                        )
                    )
                    continue
                if tool_name in TASK_TOOL_NAMES:
                    tool_input: dict[str, Any] = block.get("input") or {}
                    if tool_name == "TaskCreate":
                        if tool_use_id:
                            self._pending_task_creates[tool_use_id] = tool_input
                    elif tool_name == "TaskUpdate":
                        task_id = str(tool_input.get("taskId") or "")
                        if tool_use_id:
                            self._suppressed_result_tool_use_ids.add(tool_use_id)
                        if task_id:
                            self._task_tracker.update(
                                task_id,
                                status=tool_input.get("status"),
                                content=tool_input.get("subject"),
                                active_form=tool_input.get("activeForm"),
                                description=tool_input.get("description"),
                            )
                            events.extend(self._emit_task_snapshot())
                    else:
                        # TaskGet / TaskList: suppress result, emit nothing
                        if tool_use_id:
                            self._suppressed_result_tool_use_ids.add(tool_use_id)
                    continue
                if tool_name == SEND_USER_FILE_TOOL:
                    # Tag the files for the runtime capture sink; suppress the ack
                    # result and skip pending registration (like AskUserQuestion).
                    files = sent_user_file_paths(block.get("input") or {})
                    if tool_use_id:
                        self._suppressed_result_tool_use_ids.add(tool_use_id)
                    metadata: dict[str, Any] = {
                        "method": "assistant.tool_use",
                        "item_id": tool_use_id,
                        "tool_name": tool_name,
                        "tool_use_id": tool_use_id,
                        "payload": block,
                        "status": SessionStatus.RUNNING,
                    }
                    if files:
                        metadata["capture_host_files"] = files
                    events.append(
                        NormalizedEvent(
                            kind=EventKind.TOOL_CALL,
                            text=f"{tool_name}\n"
                            f"{json.dumps(block.get('input') or {}, indent=2)}",
                            metadata=metadata,
                            status=SessionStatus.RUNNING,
                        )
                    )
                    continue
                if tool_name in FILE_EDIT_TOOL_NAMES and tool_use_id:
                    self._file_edit_tool_use_ids.add(tool_use_id)
                input_text = json.dumps(block.get("input") or {}, indent=2)
                call_metadata: dict[str, Any] = {
                    "method": "assistant.tool_use",
                    "item_id": tool_use_id,
                    "tool_name": tool_name,
                    "tool_use_id": tool_use_id,
                    "payload": block,
                    "status": SessionStatus.RUNNING,
                }
                set_summary(call_metadata, call_summary(tool_name, block.get("input")))
                events.append(
                    NormalizedEvent(
                        kind=EventKind.TOOL_CALL,
                        text=f"{tool_name}\n{input_text}",
                        metadata=call_metadata,
                        status=SessionStatus.RUNNING,
                    )
                )
            elif bt == "thinking":
                # Progress updates still defer the end_turn note to the text sibling.
                had_thinking = True
                if (progress := visible_progress_text(block)) is not None:
                    events.append(
                        NormalizedEvent(
                            kind=EventKind.AGENT_OUTPUT,
                            text=progress,
                            metadata={
                                **progress_event_metadata(record, ordinal),
                                "status": SessionStatus.RUNNING,
                            },
                            status=SessionStatus.RUNNING,
                        )
                    )

        # Synthesize a result event when the turn is complete: stop_reason is
        # terminal (not "tool_use") and no tool_use blocks were in this record.
        # A turn's final message can split into a thinking record then a text
        # record, both stamped end_turn; defer off the thinking-only record so
        # the note lands after the visible text, and emit it at most once per
        # message id so the split does not double the note.
        already_noted = bool(message_id) and message_id in self._result_emitted_ids
        # Only an end_turn message splits its thinking and text across sibling
        # records, so the note can wait for the text. An abnormal termination
        # (e.g. max_tokens hit mid-thinking) has no text sibling coming, so its
        # note must fire on the thinking record or the turn never resolves.
        thinking_only = had_thinking and not had_text and stop_reason == "end_turn"
        if (
            stop_reason
            and stop_reason != "tool_use"
            and not has_tool_use
            and not already_noted
            and not thinking_only
        ):
            if message_id:
                self._result_emitted_ids.add(message_id)
            usage_payload: dict[str, Any] = usage if first_seen else {}
            output_tokens = int(usage.get("output_tokens") or 0)
            if stop_reason == "end_turn":
                result_text = (
                    f"Turn complete · {output_tokens} output tokens"
                    if output_tokens
                    else "Turn complete"
                )
            else:
                suffix = f" · {output_tokens} output tokens" if output_tokens else ""
                result_text = f"Turn complete ({stop_reason}){suffix}"
            events.append(
                NormalizedEvent(
                    kind=EventKind.SYSTEM_NOTE,
                    text=result_text,
                    metadata={
                        **turn_end_metadata(stop_reason),
                        "usage": usage_payload,
                        "payload": usage_payload,
                    },
                    status=SessionStatus.IDLE,
                )
            )

        return events

    def _task_notification_events(
        self, content: str, record_uuid: str | None, status: SessionStatus | None
    ) -> list[NormalizedEvent]:
        parsed = parse_task_notification(content)
        if parsed is None:
            return []
        key = task_notification_dedup_key(content)
        if key in self._seen_task_notification_keys:
            # The queued copy already posted the note; this delivery starts the
            # turn, so only the status moves.
            return _status_only(status)
        self._seen_task_notification_keys.add(key)
        if parsed.task_id in self._pending_handback_bodies:
            # Agent's own result is only a "delivered as a message" placeholder;
            # swap in the buffered hand-back report so the card carries it.
            parsed.result = self._pending_handback_bodies.pop(parsed.task_id)
        text, note_metadata = build_task_notification_metadata(
            parsed,
            record_uuid=record_uuid,
            allow_output_capture=True,
            capture_enabled=self._capture_enabled,
        )
        return [
            NormalizedEvent(
                kind=EventKind.SYSTEM_NOTE,
                text=text,
                metadata=note_metadata,
                status=status,
            )
        ]

    def _peer_message_events(
        self, content: str, operation: str, record: dict[str, Any]
    ) -> list[NormalizedEvent]:
        """Show a peer message once, as a ``message`` task notification.

        A delivered (``user``) record sets its turn-start status even when the card
        was already shown.
        """
        status = self._turn_start_status(record) if operation == "user" else None
        parsed = parse_peer_message(content)
        if parsed is None:
            return _status_only(status)
        if parsed.is_handback:
            self._pending_handback_bodies[parsed.sender_address] = parsed.body
            return _status_only(status)
        if not claim_peer_message(
            self._queued_peer_messages, parsed.dedup_key, operation
        ):
            return _status_only(status)
        raw_ts = record.get("timestamp")
        text, metadata = build_peer_message_metadata(
            parsed,
            record_uuid=record.get("uuid"),
            allow_output_capture=True,
            capture_enabled=self._capture_enabled,
            # The record's own time, so the card id matches a history import.
            ts=parse_iso_timestamp(raw_ts) if isinstance(raw_ts, str) else None,
        )
        return [
            NormalizedEvent(
                kind=EventKind.SYSTEM_NOTE, text=text, metadata=metadata, status=status
            )
        ]

    def _process_queue_operation(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        # A queued record is not delivered yet, so it never moves the session's status.
        # A task notification's ``remove`` echo is ignored; a peer message's is matched
        # to its ``enqueue``.
        operation = record.get("operation")
        content = record.get("content")
        if operation not in ("enqueue", "remove") or not isinstance(content, str):
            return []
        if starts_with_peer_element(content):
            return self._peer_message_events(content, operation, record)
        if operation != "enqueue" or "<task-notification>" not in content:
            return []
        return self._task_notification_events(content, record.get("uuid"), None)

    def _process_user(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        message: dict[str, Any] = record.get("message") or {}
        content = message.get("content")

        # The human's ``!`` command and its output: the TUI's records are the
        # pair's only source.
        if shell := shell_record_event(record):
            return [NormalizedEvent(*shell, None)]

        injected = classify_injected_user_turn(record, content)
        if injected == "task_notification" and isinstance(content, str):
            return self._task_notification_events(
                content, record.get("uuid"), self._turn_start_status(record)
            )
        if injected == "peer_message" and isinstance(content, str):
            return self._peer_message_events(content, "user", record)
        if injected == "continuation":
            return []
        if is_interrupt_marker(content):
            return self._interrupt_marker_events()
        if _is_human_prompt(record):
            return self._human_prompt_events(record)

        turn_aborted = is_user_rejection(record)
        dismissed_question = False

        # Only tool_result blocks are surfaced from user records. A user/peer
        # turn's own text is already recorded at the input boundary
        # (runtime.handle_input → _record_user_event); re-emitting the
        # transcript's copy would duplicate the message in the event stream.
        events: list[NormalizedEvent] = []
        for block in iter_content_blocks(content):
            if block.get("type") != "tool_result":
                continue
            tool_use_id = str(block.get("tool_use_id") or "")
            if tool_use_id and tool_use_id in self._dismissed_question_ids:
                self._dismissed_question_ids.discard(tool_use_id)
                if turn_aborted:
                    # The "user rejected" result the TUI writes when Waypoint
                    # Escs the popup to surface it. Drop it so the question card
                    # stays answerable.
                    dismissed_question = True
                    continue
                # A genuine terminal failure (InputValidationError, timeout) for
                # the same question — not a dismissal artifact. Let it surface so
                # the card renders closed-unanswered rather than falsely open.
            if tool_use_id and tool_use_id in self._pending_task_creates:
                create_input = self._pending_task_creates.pop(tool_use_id)
                task_id = extract_created_task_id(block) or tool_use_id
                if self._task_tracker.is_empty:
                    self._task_card_item_id = None
                self._task_tracker.create(
                    task_id,
                    content=str(create_input.get("subject") or ""),
                    active_form=create_input.get("activeForm"),
                    description=create_input.get("description"),
                    status=create_input.get("status") or "pending",
                )
                events.extend(self._emit_task_snapshot())
                continue
            if tool_use_id and tool_use_id in self._suppressed_result_tool_use_ids:
                self._suppressed_result_tool_use_ids.discard(tool_use_id)
                continue
            text = stringify_tool_result(block.get("content"))
            is_error = bool(block.get("is_error"))
            metadata: dict[str, Any] = {
                "method": "user.tool_result",
                "item_id": tool_use_id,
                "tool_use_id": tool_use_id,
                "is_error": is_error,
                "payload": block,
                "status": SessionStatus.RUNNING,
                **task_result_metadata(record.get("toolUseResult")),
            }
            if tool_use_id in self._file_edit_tool_use_ids:
                self._file_edit_tool_use_ids.discard(tool_use_id)
                if not is_error:
                    diff_preview = _diff_preview_from_tool_result(record)
                    if diff_preview is not None:
                        metadata["diff_preview"] = diff_preview
            events.append(
                NormalizedEvent(
                    kind=EventKind.TOOL_RESULT,
                    text=text,
                    metadata=metadata,
                    status=SessionStatus.RUNNING,
                )
            )

        if dismissed_question:
            self._abort.question_dismissed()
            events.extend(_status_only(SessionStatus.IDLE))
        elif turn_aborted:
            # The interrupt marker that follows ends the turn.
            self._abort.rejected(record)

        return events

    def _human_prompt_events(self, record: dict[str, Any]) -> list[NormalizedEvent]:
        # A prompt's text is recorded at the input boundary. A typed one sets no
        # status: an Esc before any output records nothing, which would strand it
        # as running.
        if record.get("promptSource") != "queued":
            self.expected_interrupt.forget_superseded()
            return []
        # The CLI can write a queued prompt ahead of the cut turn's marker, so it
        # says nothing about an interrupt still expected.
        return _status_only(self._turn_start_status(record))

    def _turn_start_status(self, record: dict[str, Any]) -> SessionStatus | None:
        """The status a delivered ``user`` record sets as it starts a turn."""
        return None if self.expected_interrupt.unanswered else delivery_status(record)

    def _interrupt_marker_events(self) -> list[NormalizedEvent]:
        resolution = self._abort.resolve()
        match self.expected_interrupt.take():
            case InterruptOrigin.SUPERSEDED:
                return []
            case InterruptOrigin.WAYPOINT:
                # Re-assert the Stop over any of the turn's records read since.
                return _status_only(SessionStatus.INTERRUPTED)
        if resolution is None:
            # A sibling's result may have landed after the dismissal.
            return _status_only(SessionStatus.IDLE)
        return [self._result_note(*resolution)]

    def _emit_task_snapshot(self) -> list[NormalizedEvent]:
        if self._task_card_item_id is None:
            self._task_card_item_id = uuid.uuid4().hex
        todos = self._task_tracker.snapshot()
        return [
            NormalizedEvent(
                kind=EventKind.TOOL_RESULT,
                text=format_task_snapshot(todos),
                metadata={
                    "method": "assistant.task_update",
                    "item_id": self._task_card_item_id,
                    "item_type": "todo_list",
                    "tool_name": "TodoWrite",
                    "payload": {"input": {"todos": todos}},
                    "status": SessionStatus.RUNNING,
                },
                status=SessionStatus.RUNNING,
            )
        ]


def _is_human_prompt(record: dict[str, Any]) -> bool:
    origin = record.get("origin")
    return isinstance(origin, dict) and origin.get("kind") == "human"


# The tag naming a slash command in its record.
_COMMAND_NAME_RE = re.compile(r"<command-name>(/[^<]+)</command-name>")
# The tag holding a slash command's arguments.
_COMMAND_ARGS_RE = re.compile(r"<command-args>(.*)</command-args>", re.DOTALL)


@dataclass(frozen=True)
class TypedPrompt:
    """A line the TUI took from its input."""

    # The line as it was typed.
    text: str
    # The transcript record's timestamp.
    submitted_at: datetime
    # Whether it was entered behind a turn's earlier message.
    queued: bool = False
    # Whether it is a command the CLI runs itself, such as /context, which is no
    # message of a turn.
    local_command: bool = False

    def matches(self, message: str) -> bool:
        """Whether typing ``message`` into the pane gives this line."""
        return compact_as_typed(message) == strip_whitespace(self.text)


# What Claude records for every model picked in the pane: typed, from the picker,
# or for the session only.
_MODEL_PICK_RE = re.compile(r"<local-command-stdout>Set model to `([^`]+)`")


def picked_model(record: dict[str, Any]) -> str | None:
    """The name of the model a record shows was picked with ``/model``, by the
    human or by Waypoint's own switch back, else None."""
    if record.get("type") != "user" or _is_human_prompt(record):
        return None
    content = (record.get("message") or {}).get("content")
    if not isinstance(content, str) or not (match := _MODEL_PICK_RE.match(content)):
        return None
    return match[1]


def is_model_command_record(record: dict[str, Any]) -> bool:
    """Whether a record is the ``/model`` line Claude writes as its selector
    closes without a pick."""
    match record:
        case {"type": "system", "subtype": "local_command", "content": str(content)}:
            return _typed_command(content) == "/model"
    return False


def is_model_kept_record(record: dict[str, Any]) -> bool:
    """Whether a record says the ``/model`` selector closed with the model
    kept."""
    match record:
        case {"type": "system", "subtype": "local_command", "content": str(content)}:
            return content.startswith("<local-command-stdout>Kept model as ")
    return False


def typed_prompt(record: dict[str, Any]) -> TypedPrompt | None:
    """The input line a transcript record shows the TUI took, else None.

    A running turn takes a prompt in as a ``queued_command`` attachment, stamped
    when it was entered. Slash and ``!`` commands are recorded as tags, mostly
    without an origin. A message with an image is recorded as blocks, its text
    holding the image's chip.
    """
    match record:
        case {"type": "user", "message": {"content": str(content)}}:
            text = _typed_command(content)
            if text is None and _is_human_prompt(record):
                text = content
        case {"type": "user", "message": {"content": list(content)}}:
            text = _blocks_text(content) if _is_human_prompt(record) else None
        case {"type": "system", "subtype": "local_command", "content": str(content)}:
            text = _typed_command(content)
        case {
            "type": "attachment",
            "attachment": {"type": "queued_command", "prompt": str(content)} as queued,
        }:
            text = content if _is_human_prompt(queued) else None
        case {
            "type": "attachment",
            "attachment": {"type": "queued_command", "prompt": list(content)} as queued,
        }:
            text = _blocks_text(content) if _is_human_prompt(queued) else None
        case _:
            return None
    stamp = record.get("timestamp")
    if text is None or not isinstance(stamp, str):
        return None
    if (submitted_at := parse_iso_timestamp(stamp)) is None:
        return None
    attached = record.get("type") == "attachment"
    queued = attached or record.get("promptSource") == "queued"
    local_command = not (attached or _is_human_prompt(record))
    return TypedPrompt(text, submitted_at, queued, local_command)


def _blocks_text(content: list[Any]) -> str | None:
    """The text blocks of a message recorded as blocks, or None without one."""
    texts = [
        str(block.get("text") or "")
        for block in iter_content_blocks(content)
        if block.get("type") == "text"
    ]
    return "\n".join(texts) or None


def _typed_command(content: str) -> str | None:
    """The ``!`` or slash command line a command record stands for."""
    if (command := shell_input_command(content)) is not None:
        return f"!{command}"
    if not content.startswith(("<command-name>", "<command-message>")):
        return None
    if (name := _COMMAND_NAME_RE.search(content)) is None:
        return None
    args = _COMMAND_ARGS_RE.search(content)
    return f"{name[1]} {args[1]}" if args and args[1] else name[1]


def _status_only(status: SessionStatus | None) -> list[NormalizedEvent]:
    if status is None:
        return []
    return [
        NormalizedEvent(
            kind=EventKind.STATUS_UPDATE, text="", metadata={}, status=status
        )
    ]


def _diff_preview_from_tool_result(record: dict[str, Any]) -> dict[str, Any] | None:
    """Build an applied-phase diff preview from an edit's ``toolUseResult``."""
    files = files_from_claude_tool_result(record.get("toolUseResult"))
    if not files:
        return None
    preview = build_preview("applied", files)
    return preview.model_dump(mode="json") if preview else None


_LOCAL_COMMAND_OUTPUT_RE = re.compile(
    r"<local-command-(?:stdout|stderr)>(.*?)</local-command-(?:stdout|stderr)>",
    re.DOTALL,
)
_LOCAL_COMMAND_MAX_LEN = 500


def _strip_local_command_output(content: Any) -> str:
    """Pull the human-readable text out of a local_command record's content."""
    if not isinstance(content, str):
        return ""
    parts = _LOCAL_COMMAND_OUTPUT_RE.findall(content)
    text = "\n".join(parts).strip() if parts else content.strip()
    if len(text) > _LOCAL_COMMAND_MAX_LEN:
        text = text[: _LOCAL_COMMAND_MAX_LEN - 1].rstrip() + "…"
    return text
