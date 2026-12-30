from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from openai_codex.client import CodexClient, CodexConfig, _resolve_codex_bin
from openai_codex.errors import (
    InvalidRequestError,
    MethodNotFoundError,
    TransportClosedError,
)
from openai_codex.generated.v2_all import (
    ModelListResponse,
    SkillsListResponse,
    ThreadInjectItemsResponse,
    ThreadShellCommandResponse,
    ThreadTurnsListResponse,
)

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.backends.base import ShellOutputUnavailable
from waypoint.backends.codex._sdk_compat import (
    start_compaction_turn,
    start_thread_turn,
)
from waypoint.backends.codex.event_registry import (
    COMMAND_OUTPUT_DELTA,
    REASONING_DELTA_METHODS,
    REASONING_ITEM_KIND,
    TOOL_RESULT_DELTA_METHODS,
    extract_tool_name,
    is_known_method,
    is_user_shell,
    persisted_item,
    render_notification,
)
from waypoint.backends.codex.normalize import (
    TURN_DIFF_METHOD,
    diff_preview_for_approval,
    diff_preview_for_notification,
    error_text,
    extract_item,
    extract_item_id,
    format_approval_text,
    is_retryable_error,
    payload_to_dict,
    plan_metadata_for_item,
    plan_todo_items,
    set_completed_outcome,
)
from waypoint.backends.codex.questions import apply_async_question
from waypoint.backends.codex.subagents import (
    SUBAGENT_ITEM_TYPE,
    ReportReadTimeout,
    ReportSource,
    SubagentReport,
    read_report_within_deadline,
    report_source,
    with_report,
)
from waypoint.backends.diff_preview import DiffPreviewPayload, preview_to_metadata
from waypoint.backends.events import (
    INTERACTION_METADATA_KEY,
    InteractionEnvelope,
    user_shell_result,
)
from waypoint.backends.task_notifications import CAPTURE_DISABLED
from waypoint.schemas import (
    EventKind,
    SessionContextUsage,
    SessionRateLimitUsage,
    SessionStatus,
    TokenUsageRecord,
)

log = logging.getLogger("waypoint.codex")

# How long a manual compaction, or a shell command, may take to surface its turn
# before the session settles without progress.
COMPACTION_TURN_TIMEOUT_SECONDS = 10.0
# How long a turn the server opened waits for the stream of the turn it follows.
_STREAM_END_WAIT_SECONDS = 5.0
# Lets the app-server that won a start race finish with the Codex home.
_RESTART_DELAY_SECONDS = 1.0
# What the app server answers a steer into a turn that has ended.
_NO_ACTIVE_TURN = "no active turn to steer"


def _newest_turn_id(client: CodexClient, thread_id: str) -> str | None:
    """The id of the thread's last turn. Blocking."""
    try:
        turns: list[Any] = client.request(
            "thread/turns/list",
            {"threadId": thread_id, "limit": 1, "sortDirection": "desc"},
            response_model=ThreadTurnsListResponse,
        ).data
    except (InvalidRequestError, MethodNotFoundError):
        # A CLI without the paginated reads hydrates the whole thread.
        turns = client.thread_read(thread_id, True).thread.turns[-1:]
    return turns[0].id if turns else None


def _inject_items(
    client: CodexClient, thread_id: str, items: list[dict[str, Any]]
) -> None:
    """Give the thread ``items`` as its history. Blocking."""
    params: dict[str, Any] = {"threadId": thread_id, "items": items}
    client.request(
        "thread/inject_items", params, response_model=ThreadInjectItemsResponse
    )


class CodexItemsRefusedError(RuntimeError):
    """The app server did not take the items a new thread was to start with."""


class CodexCompactingError(RuntimeError):
    """Input arrived while a manual compaction owns the thread."""

    def __init__(self) -> None:
        super().__init__(
            "Codex is compacting the conversation; send again when it finishes"
        )


class CodexBusyError(RuntimeError):
    """A shell command arrived while an approval holds the app server's reader."""


# Refusals for each server request when the turn is interrupted. `cancel` on
# command/file approvals also ends the turn.
_INTERRUPT_RESPONSES: dict[str, dict[str, Any]] = {
    "item/commandExecution/requestApproval": {"decision": "cancel"},
    "item/fileChange/requestApproval": {"decision": "cancel"},
    "applyPatchApproval": {"decision": "abort"},
    "execCommandApproval": {"decision": "abort"},
    "mcpServer/elicitation/request": {"action": "cancel"},
    "item/tool/requestUserInput": {"answers": {}},
    "item/permissions/requestApproval": {"permissions": {}},
}


def _interrupt_response(method: str) -> dict[str, Any]:
    return dict(_INTERRUPT_RESPONSES.get(method, {"decision": "decline"}))


ApprovalDecisionHandler = Callable[
    [str, EventKind, str, dict[str, Any], SessionStatus | None],
    Coroutine[Any, Any, None],
]
ApprovalCallback = Callable[[str, dict[str, Any] | None], dict[str, Any]]
ClientFactory = Callable[[str, ApprovalCallback], CodexClient]
SessionUpdateCallback = Callable[[str, dict[str, Any], bool], Awaitable[Any]]
TokenUsageCallback = Callable[[str, TokenUsageRecord, bool], Awaitable[Any]]


def default_client_factory(cwd: str, approval_handler: ApprovalCallback) -> CodexClient:
    return CodexClient(
        config=CodexConfig(
            cwd=cwd,
            client_name="waypoint",
            client_title="Waypoint",
        ),
        approval_handler=approval_handler,
    )


def _apply_codex_args(
    base: ClientFactory | None,
    cli_args: tuple[str, ...],
    config_overrides: tuple[str, ...],
    launch_env: dict[str, str] | None = None,
    local_bin: str | None = None,
) -> ClientFactory | None:
    """Wrap *base* so it injects *cli_args* / *config_overrides* into local launches.

    Remote factories use ``launch_args_override`` (the entire SSH command),
    so the lists were already baked in by ``build_remote_codex_client_factory``
    before this function is called — return remote factories as-is.

    Local launches normally use ``CodexConfig`` (which only exposes a
    ``config_overrides`` slot, not raw flags). When *cli_args* is non-empty
    we have to fall back to ``launch_args_override`` and assemble the argv
    ourselves so the raw flags reach codex; otherwise we use the simpler
    ``config_overrides`` slot.

    *local_bin* is the resolved absolute path to a system codex binary
    (already existence-checked by the caller). ``None`` means "use the binary
    bundled with the pinned openai-codex SDK". A non-None value forces the
    local factory to be built even with no other args so the configured
    binary is honored.
    """
    if not cli_args and not config_overrides and not launch_env and not local_bin:
        return base
    if base is not None:
        # Remote factory — args were baked in at construction; return as-is.
        return base

    def _local(cwd: str, approval_handler: ApprovalCallback) -> CodexClient:
        if cli_args:
            argv: list[str] = [local_bin or str(_resolve_codex_bin(CodexConfig()))]
            argv.extend(cli_args)
            for kv in config_overrides:
                argv.extend(["--config", kv])
            argv.extend(["app-server", "--listen", "stdio://"])
            return CodexClient(
                config=CodexConfig(
                    launch_args_override=tuple(argv),
                    cwd=cwd,
                    env=launch_env,
                    client_name="waypoint",
                    client_title="Waypoint",
                ),
                approval_handler=approval_handler,
            )
        return CodexClient(
            config=CodexConfig(
                codex_bin=local_bin,
                cwd=cwd,
                client_name="waypoint",
                client_title="Waypoint",
                config_overrides=config_overrides,
                env=launch_env,
            ),
            approval_handler=approval_handler,
        )

    return _local


@dataclass
class PendingApproval:
    method: str
    params: dict[str, Any]
    approval_id: str = field(default_factory=lambda: str(uuid4()))
    event: threading.Event = field(default_factory=threading.Event)
    response: dict[str, Any] | None = None


@dataclass
class CodexSessionState:
    session_id: str
    cwd: str
    client: CodexClient
    # Serializes Waypoint-initiated requests. Notification reads skip it: the
    # SDK routes responses on its own reader thread, so a stream parked on the
    # next notification must not block a steer or interrupt.
    request_lock: asyncio.Lock
    thread_id: str
    active_turn_id: str | None = None
    stream_task: asyncio.Task[None] | None = None
    pending_approval: PendingApproval | None = None
    # Set while an interrupt is in flight; read on the SDK reader thread.
    interrupting: bool = False
    streamed_tool_result_ids: set[str] = field(default_factory=set)
    streamed_reasoning_ids: set[str] = field(default_factory=set)
    # Drains notifications that carry no turn id for the client's lifetime.
    notification_thread: threading.Thread | None = None
    # A manual compaction owns the thread from /compact until its turn ends.
    compacting: bool = False
    # Turn starts in flight, including a command's adopted turn and a steer's
    # fallback; a /compact reads a nonzero count as the thread being busy.
    starting_turns: int = 0
    # An interrupt that arrived before the compaction turn's id was known.
    interrupt_pending: bool = False
    # Ids of the command items the human ran, which carry their ``source`` on
    # their start but not on their output deltas.
    user_shell_item_ids: set[str] = field(default_factory=set)
    # How many of the human's commands have started, so a request can tell its own
    # showed up in a turn already streaming.
    user_shell_started: int = 0
    # Held from a command's request until its start is counted, so the next
    # command's baseline includes it.
    shell_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    unknown_methods_logged: set[str] = field(default_factory=set)
    logged_methods: set[str] = field(default_factory=set)
    file_diff_previews: dict[str, DiffPreviewPayload] = field(default_factory=dict)
    # Most recent model selection. Codex's protocol exposes model as a per-turn
    # override that persists, so we apply it on every turn_start to keep the
    # waypoint contract — "set once, apply going forward" — even across
    # restarts.
    model: str | None = None
    # Same shape as `model` for reasoning-effort: re-emit on each turn_start so
    # the override survives restarts and turn reuse.
    effort: str | None = None
    context_usage_signature: (
        tuple[int, int | None, tuple[tuple[str, int], ...]] | None
    ) = None
    rate_limit_usage_snapshot: SessionRateLimitUsage | None = None
    rate_limit_usage_signature: str | None = None
    rate_limit_probe: Callable[[], Awaitable[SessionRateLimitUsage | None]] | None = (
        None
    )
    rate_limit_refresh_task: asyncio.Task[None] | None = None
    report_reader: concurrent.futures.ThreadPoolExecutor = field(
        default_factory=lambda: concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="codex-subagent-report"
        )
    )
    # Reads still running past their deadline. While any is, a new read would
    # only queue behind it until its own deadline, so reads are skipped.
    stuck_report_reads: int = 0


class CodexAppServerAdapter:
    def __init__(
        self,
        emit_event: ApprovalDecisionHandler,
        on_session_update: SessionUpdateCallback | None = None,
        on_token_usage: TokenUsageCallback | None = None,
        client_factory: ClientFactory | None = None,
        task_output_capture_enabled: bool = True,
        finish_item: Callable[[str, str], None] | None = None,
    ) -> None:
        self._emit_event = emit_event
        self._finish_item = finish_item
        self._task_output_capture_enabled = task_output_capture_enabled
        self._on_session_update = on_session_update
        self._on_token_usage = on_token_usage
        self._client_factory = client_factory or default_client_factory
        self._sessions: dict[str, CodexSessionState] = {}
        # Sessions whose app-server is starting, each with the event that a
        # terminate sets.
        self._starting: dict[str, asyncio.Event] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start_session(
        self,
        session_id: str,
        cwd: str,
        client_factory_override: ClientFactory | None = None,
        model: str | None = None,
        effort: str | None = None,
        custom_args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        launch_env: dict[str, str] | None = None,
    ) -> str:
        effective_factory = _apply_codex_args(
            client_factory_override,
            tuple(custom_args or []),
            tuple(config_overrides or []),
            launch_env or {},
        )
        thread_params: dict[str, Any] = {"cwd": cwd}
        if model:
            thread_params["model"] = model
        if effort:
            # Codex SDK accepts the level under thread `config` per
            # `model_reasoning_effort`; this seeds the thread default.
            thread_params["config"] = {"model_reasoning_effort": effort}
        state, started = await self._start_server(
            session_id,
            cwd,
            lambda client: client.thread_start(thread_params),
            client_factory_override=effective_factory,
            model=model,
            effort=effort,
        )
        state.thread_id = started.thread.id
        state.model = model or getattr(started, "model", None)
        self._start_notification_pump(state)
        return state.thread_id

    async def restore_session(
        self,
        session_id: str,
        cwd: str,
        thread_id: str,
        client_factory_override: ClientFactory | None = None,
        model: str | None = None,
        effort: str | None = None,
        custom_args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        launch_env: dict[str, str] | None = None,
    ) -> None:
        effective_factory = _apply_codex_args(
            client_factory_override,
            tuple(custom_args or []),
            tuple(config_overrides or []),
            launch_env or {},
        )
        state, resumed = await self._start_server(
            session_id,
            cwd,
            lambda client: client.thread_resume(thread_id),
            thread_id=thread_id,
            client_factory_override=effective_factory,
            model=model,
            effort=effort,
        )
        state.model = model or getattr(resumed, "model", None)
        self._start_notification_pump(state)

    async def start_thread_with_items(
        self,
        session_id: str,
        cwd: str,
        items: Sequence[dict[str, Any]],
        client_factory_override: ClientFactory | None = None,
        model: str | None = None,
        effort: str | None = None,
        custom_args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        launch_env: dict[str, str] | None = None,
    ) -> str:
        """Start a thread whose history is ``items``. It is archived if they are
        not taken."""
        thread_id = await self.start_session(
            session_id,
            cwd,
            client_factory_override=client_factory_override,
            model=model,
            effort=effort,
            custom_args=custom_args,
            config_overrides=config_overrides,
            launch_env=launch_env,
        )
        state = self._require_session(session_id)
        try:
            await self._call_client(
                state, _inject_items, state.client, thread_id, list(items)
            )
        except BaseException as exc:
            with suppress(Exception):
                await self.archive_thread(session_id)
            await self.terminate_session(session_id)
            if isinstance(exc, Exception):
                raise CodexItemsRefusedError(str(exc)) from exc
            raise
        return thread_id

    async def fork_session(
        self,
        session_id: str,
        cwd: str,
        thread_id: str,
        client_factory_override: ClientFactory | None = None,
        model: str | None = None,
        effort: str | None = None,
        custom_args: list[str] | None = None,
        config_overrides: list[str] | None = None,
        launch_env: dict[str, str] | None = None,
        last_turn_id: str | None = None,
    ) -> str:
        effective_factory = _apply_codex_args(
            client_factory_override,
            tuple(custom_args or []),
            tuple(config_overrides or []),
            launch_env or {},
        )
        fork_params: dict[str, Any] = {}
        if model:
            fork_params["model"] = model
        if effort:
            fork_params["config"] = {"model_reasoning_effort": effort}
        if last_turn_id:
            fork_params["lastTurnId"] = last_turn_id
        state, forked = await self._start_server(
            session_id,
            cwd,
            lambda client: client.thread_fork(thread_id, fork_params),
            client_factory_override=effective_factory,
            model=model,
            effort=effort,
        )
        if last_turn_id:
            await self._require_cut(state, forked.thread.id, last_turn_id)
        state.thread_id = forked.thread.id
        state.model = model or getattr(forked, "model", None)
        self._start_notification_pump(state)
        return state.thread_id

    async def _require_cut(
        self, state: CodexSessionState, thread_id: str, last_turn_id: str
    ) -> None:
        """Fail, and archive the fork, unless it ends at ``last_turn_id``: an app
        server that does not know the parameter forks the whole thread."""
        if await self._open_thread(state, _newest_turn_id, state.client, thread_id) == (
            last_turn_id
        ):
            return
        with suppress(Exception):
            await self._call_client(state, state.client.thread_archive, thread_id)
        await self.terminate_session(state.session_id)
        raise RuntimeError("Codex forked more of the conversation than was asked")

    async def archive_thread(self, session_id: str) -> None:
        """Archive the thread ``session_id`` runs, as a failed fork's."""
        state = self._require_session(session_id)
        await self._call_client(state, state.client.thread_archive, state.thread_id)

    async def register_rate_limit_probe(
        self,
        session_id: str,
        probe: Callable[[], Awaitable[SessionRateLimitUsage | None]],
        *,
        refresh_interval_seconds: float = 60.0,
    ) -> None:
        state = self._require_session(session_id)
        state.rate_limit_probe = probe
        if state.rate_limit_refresh_task is not None:
            state.rate_limit_refresh_task.cancel()
        state.rate_limit_refresh_task = asyncio.create_task(
            self._refresh_rate_limit_usage_loop(
                state, refresh_interval_seconds=refresh_interval_seconds
            )
        )

    async def force_refresh_rate_limit_usage(self, session_id: str) -> None:
        # User-driven path: run the registered probe inline so the caller's
        # response carries the fresh snapshot instead of racing the WS push.
        state = self._sessions.get(session_id)
        if state is None:
            return
        await self._refresh_rate_limit_usage(state)

    async def _start_server(
        self,
        session_id: str,
        cwd: str,
        bind: Callable[[CodexClient], Any],
        *,
        thread_id: str = "",
        client_factory_override: ClientFactory | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> tuple[CodexSessionState, Any]:
        """Start an app-server and bind it to its thread with ``bind``, once more
        if the server dies on the way: two starting at once on one Codex home can
        race on its state databases, and one exits."""
        attempts = 2
        terminated = self._starting[session_id] = asyncio.Event()
        try:
            while True:
                attempts -= 1
                try:
                    state = await self._spawn_session(
                        session_id,
                        cwd,
                        thread_id=thread_id,
                        client_factory_override=client_factory_override,
                        model=model,
                        effort=effort,
                    )
                    if terminated.is_set():
                        # The terminate found no session to close.
                        await self._close_session(session_id)
                        raise TransportClosedError("terminated while starting")
                    return state, await self._open_thread(state, bind, state.client)
                except (TransportClosedError, BrokenPipeError):
                    # A terminate closes the client, which reads the same.
                    if not attempts or terminated.is_set():
                        raise
                    log.warning(
                        "codex app-server exited while starting; starting it again",
                        exc_info=True,
                        extra={"session_id": session_id},
                    )
                    with suppress(TimeoutError):
                        async with asyncio.timeout(_RESTART_DELAY_SECONDS):
                            await terminated.wait()
                    if terminated.is_set():
                        raise
        finally:
            if self._starting.get(session_id) is terminated:
                del self._starting[session_id]

    async def _spawn_session(
        self,
        session_id: str,
        cwd: str,
        thread_id: str = "",
        client_factory_override: ClientFactory | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> CodexSessionState:
        self._loop = asyncio.get_running_loop()
        holder: dict[str, CodexSessionState] = {}

        def approval_handler(
            method: str, params: dict[str, Any] | None
        ) -> dict[str, Any]:
            state = holder["state"]
            payload = params or {}
            if state.interrupting:
                # Parking here would hold the interrupt's response behind this
                # reader thread.
                return _interrupt_response(method)
            pending = PendingApproval(method=method, params=payload)
            state.pending_approval = pending
            item_id = payload.get("itemId")
            cached_preview = (
                state.file_diff_previews.get(item_id)
                if isinstance(item_id, str)
                else None
            )
            diff_preview = diff_preview_for_approval(method, payload, cached_preview)
            approval_text = format_approval_text(method, payload)
            interaction = InteractionEnvelope(
                kind="approval",
                request_id=pending.approval_id,
                title=approval_text,
            )

            async def emit_request() -> None:
                # An interrupt may have cancelled the approval before this ran;
                # a card recorded after its invalidation note would never clear.
                if pending.event.is_set():
                    return
                await self._emit_event(
                    state.session_id,
                    EventKind.APPROVAL_REQUEST,
                    approval_text,
                    {
                        "method": method,
                        "approval_id": pending.approval_id,
                        "item_id": item_id,
                        "request": payload,
                        "status": SessionStatus.WAITING_INPUT,
                        INTERACTION_METADATA_KEY: interaction.to_metadata(),
                        **preview_to_metadata(diff_preview),
                    },
                    SessionStatus.WAITING_INPUT,
                )

            if self._loop is not None:
                asyncio.run_coroutine_threadsafe(emit_request(), self._loop)
            pending.event.wait()
            state.pending_approval = None
            return pending.response or {"decision": "decline"}

        factory = client_factory_override or self._client_factory
        client = factory(cwd, approval_handler)
        starting = asyncio.ensure_future(asyncio.to_thread(client.start))
        try:
            await asyncio.shield(starting)
            await asyncio.to_thread(client.initialize)
        except BaseException:
            # ``start`` cannot be interrupted, and ``close`` is a no-op until it
            # has spawned the process.
            starting.add_done_callback(lambda _: _close_detached(client))
            raise
        state = CodexSessionState(
            session_id=session_id,
            cwd=cwd,
            client=client,
            request_lock=asyncio.Lock(),
            thread_id=thread_id,
            model=model,
            effort=effort,
        )
        holder["state"] = state
        self._sessions[session_id] = state
        return state

    async def _open_thread(
        self, state: CodexSessionState, func: Callable[..., Any], *args: Any
    ) -> Any:
        """Run the RPC that binds the client to its thread, disposing of the
        client when it fails."""
        try:
            return await self._call_client(state, func, *args)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                # ``_close_session`` closes on the executor, so this goes first.
                _close_detached(state.client)
            await self._close_session(state.session_id)
            raise

    def _start_notification_pump(self, state: CodexSessionState) -> None:
        thread = threading.Thread(
            target=self._pump_notifications,
            args=(state, asyncio.get_running_loop()),
            name=f"codex-notifications-{state.session_id}",
            daemon=True,
        )
        state.notification_thread = thread
        thread.start()

    async def send_input(
        self,
        session_id: str,
        text: str,
        turn_params: dict[str, Any] | None = None,
    ) -> None:
        state = self._require_session(session_id)
        if state.compacting:
            raise CodexCompactingError()
        if state.active_turn_id is None:
            # turn_steer doesn't accept params in the current Codex SDK;
            # policy / reviewer / model overrides only land via turn_start.
            # Override values persist to subsequent turns per SDK semantics,
            # so we re-emit the session's model on every turn_start to keep
            # waypoint's "set once, apply going forward" contract intact even
            # after a restore.
            await self._start_turn(state, text, turn_params)
            return
        await self._steer(state, text, turn_params)

    async def send_input_items(
        self,
        session_id: str,
        items: list[dict[str, Any]],
        turn_params: dict[str, Any] | None = None,
    ) -> None:
        state = self._require_session(session_id)
        if state.compacting:
            raise CodexCompactingError()
        if state.active_turn_id is None:
            await self._start_turn(state, items, turn_params)
            return
        await self._steer(state, items, turn_params)

    async def _steer(
        self,
        state: CodexSessionState,
        turn_input: str | list[dict[str, Any]],
        turn_params: dict[str, Any] | None,
    ) -> None:
        """Add input to the running turn. A turn can end at the server before its
        end reaches the stream, as a shell command's does within milliseconds; the
        server then takes no steer, and the input starts a turn once that stream
        has ended or the wait for it has run out."""
        try:
            await self._call_client(
                state,
                state.client.turn_steer,
                state.thread_id,
                state.active_turn_id,
                turn_input,
            )
        except InvalidRequestError as exc:
            if exc.message != _NO_ACTIVE_TURN:
                raise
        else:
            return
        # Held until the turn starts, so a /compact in the window sees the thread as
        # busy.
        state.starting_turns += 1
        try:
            await self._await_stream_end(state)
            await self._start_turn(state, turn_input, turn_params)
        finally:
            state.starting_turns -= 1

    async def _start_turn(
        self,
        state: CodexSessionState,
        turn_input: str | list[dict[str, Any]],
        turn_params: dict[str, Any] | None,
    ) -> None:
        # Held across the turn_start round trip, while active_turn_id is still
        # unset, so a /compact in that window sees the thread as busy.
        state.starting_turns += 1
        try:
            merged = self._build_turn_params(state, turn_params)
            if merged:
                started = await self._call_client(
                    state,
                    state.client.turn_start,
                    state.thread_id,
                    turn_input,
                    merged,
                )
            else:
                started = await self._call_client(
                    state, state.client.turn_start, state.thread_id, turn_input
                )
        finally:
            state.starting_turns -= 1
        state.active_turn_id = started.turn.id
        state.stream_task = asyncio.create_task(
            self._stream_turn(state, started.turn.id)
        )

    async def list_skills(
        self,
        session_id: str,
        *,
        force_reload: bool = False,
    ) -> list[dict[str, Any]]:
        state = self._require_session(session_id)
        params: dict[str, Any] = {"cwds": [state.cwd], "forceReload": force_reload}
        response = await self._call_client(
            state,
            lambda: state.client.request(
                "skills/list",
                params,
                response_model=SkillsListResponse,
            ),
        )
        skills: list[dict[str, Any]] = []
        for entry in response.data:
            for skill in entry.skills:
                payload = skill.model_dump(mode="json", by_alias=True)
                # openai-codex 0.154 adds this optional field. Keep the
                # established Waypoint contract when the server has no plugin.
                if payload.get("pluginId") is None:
                    payload.pop("pluginId", None)
                skills.append(payload)
        return skills

    def _build_turn_params(
        self,
        state: CodexSessionState,
        caller_params: dict[str, Any] | None,
    ) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        if state.model:
            merged["model"] = state.model
        if state.effort:
            # turn_start accepts `effort` directly; the SDK forwards it as the
            # per-turn override that persists for subsequent turns.
            merged["effort"] = state.effort
        if caller_params:
            # Caller-supplied entries always win — a per-turn override beats the
            # session's sticky default.
            merged.update(caller_params)
        return merged

    async def interrupt(self, session_id: str) -> None:
        state = self._require_session(session_id)
        if state.compacting and state.active_turn_id is None:
            state.interrupt_pending = True
            return
        if state.active_turn_id is None:
            return
        state.interrupting = True
        try:
            cancelled_approval = self._cancel_pending_approval(state)
            if cancelled_approval:
                await self._emit_event(
                    state.session_id,
                    EventKind.SYSTEM_NOTE,
                    "Pending approval cancelled by interrupt",
                    {
                        "method": "approval.invalidated",
                        "approval_id": cancelled_approval.approval_id,
                        "status": SessionStatus.RUNNING,
                    },
                    SessionStatus.RUNNING,
                )
            try:
                await self._call_client(
                    state,
                    state.client.turn_interrupt,
                    state.thread_id,
                    state.active_turn_id,
                )
            except Exception:
                # Cancelling a command/file approval already ends the turn, so the
                # interrupt can race it and find no active turn.
                if not cancelled_approval:
                    raise
                log.debug(
                    "codex turn_interrupt after approval cancel failed",
                    exc_info=True,
                    extra={"session_id": session_id},
                )
        finally:
            state.interrupting = False

    def _cancel_pending_approval(
        self, state: CodexSessionState
    ) -> PendingApproval | None:
        """The SDK runs the approval handler on its only reader thread, so
        while one is open no response is routed: not the interrupt's, and not
        that of a steer holding the request lock."""
        pending = state.pending_approval
        if pending is None:
            return None
        pending.response = _interrupt_response(pending.method)
        state.pending_approval = None
        pending.event.set()
        return pending

    def begin_compaction(self, session_id: str) -> None:
        """Reserve the thread for a manual compaction, before the caller awaits
        anything, so a concurrent request sees it as busy."""
        state = self._require_session(session_id)
        if state.active_turn_id is not None or state.starting_turns:
            raise RuntimeError(
                "cannot compact while a codex turn is active; interrupt first"
            )
        if state.compacting:
            raise RuntimeError("codex is already compacting this thread")
        state.compacting = True

    def abandon_compaction(self, session_id: str) -> None:
        """Release a reservation whose compaction never started."""
        state = self._sessions.get(session_id)
        if state is not None and state.stream_task is None:
            state.compacting = False

    async def compact_thread(self, session_id: str, *, reserved: bool = False) -> None:
        """Start a manual compaction and stream it as a turn.

        Returns once the compaction is queued; its progress, the "Context
        compacted" note, and the settle to idle arrive through the stream.
        ``reserved`` means the caller already holds ``begin_compaction``.
        """
        if not reserved:
            self.begin_compaction(session_id)
        state = self._require_session(session_id)
        state.stream_task = asyncio.create_task(self._run_compaction(state))

    async def _run_compaction(self, state: CodexSessionState) -> None:
        cancelled = threading.Event()
        try:
            turn_id = await asyncio.to_thread(
                start_compaction_turn,
                state.client,
                state.thread_id,
                COMPACTION_TURN_TIMEOUT_SECONDS,
                cancelled,
            )
        except asyncio.CancelledError:
            cancelled.set()
            raise
        except Exception as exc:  # noqa: BLE001
            _end_compaction(state)
            log.exception(
                "codex compaction failed to start",
                extra={"session_id": state.session_id, "thread_id": state.thread_id},
            )
            await self._emit_event(
                state.session_id,
                EventKind.SYSTEM_NOTE,
                f"Codex compaction failed: {exc}",
                {"status": SessionStatus.IDLE},
                SessionStatus.IDLE,
            )
            return
        if turn_id is None:
            _end_compaction(state)
            await self._emit_event(
                state.session_id,
                EventKind.SYSTEM_NOTE,
                "Compaction started; progress is unavailable",
                {"status": SessionStatus.IDLE},
                SessionStatus.IDLE,
            )
            return
        state.active_turn_id = turn_id
        if state.interrupt_pending:
            state.interrupt_pending = False
            try:
                await self._call_client(
                    state, state.client.turn_interrupt, state.thread_id, turn_id
                )
            except Exception:  # noqa: BLE001
                log.debug(
                    "codex compaction interrupt failed",
                    exc_info=True,
                    extra={"session_id": state.session_id},
                )
        await self._stream_turn(state, turn_id)

    async def run_shell_command(self, session_id: str, command: str) -> None:
        """Run ``command`` for the human with ``thread/shellCommand``.

        The server runs it at once, beside a turn in progress, whose stream then
        carries its items. With no turn running it opens a turn of its own, which
        no one subscribed to: it is taken over here and streamed like a
        compaction's, so the command's items and the status they set arrive.
        """
        state = self._require_session(session_id)
        params: dict[str, Any] = {"threadId": state.thread_id, "command": command}

        # Read under the thread's start lock, so an earlier command's start is not
        # this one's.
        started = 0

        def start() -> None:
            nonlocal started
            started = state.user_shell_started
            state.client.request(
                "thread/shellCommand",
                params,
                response_model=ThreadShellCommandResponse,
            )

        def reported() -> bool:
            return state.user_shell_started > started

        async with state.shell_lock:
            # Checked under the lock: a command ahead of this one may have let a
            # compaction or an approval in.
            if state.compacting:
                raise CodexCompactingError()
            if state.pending_approval is not None:
                raise CodexBusyError(
                    "Codex is waiting on an approval; answer it before running a command"
                )
            # Held until the new turn is adopted, so a /compact in the window sees
            # the thread as busy.
            state.starting_turns += 1
            cancelled = threading.Event()
            try:
                turn_id = await asyncio.to_thread(
                    start_thread_turn,
                    state.client,
                    state.thread_id,
                    start,
                    COMPACTION_TURN_TIMEOUT_SECONDS,
                    cancelled,
                    reported,
                )
                if turn_id is not None:
                    await self._adopt_turn(state, turn_id)
                    await self._await_user_shell_start(state, reported)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            finally:
                state.starting_turns -= 1
        if turn_id is None and not reported():
            raise ShellOutputUnavailable(
                "Codex did not report the command, so its output is unavailable"
            )

    @staticmethod
    async def _await_user_shell_start(
        state: CodexSessionState, reported: Callable[[], bool]
    ) -> None:
        """Wait until the adopted turn's stream counts the command's start, which
        the next command's baseline needs, or ends, or the timeout passes."""
        stream = state.stream_task
        deadline = time.monotonic() + COMPACTION_TURN_TIMEOUT_SECONDS
        while not reported() and stream is not None and not stream.done():
            if time.monotonic() >= deadline:
                return
            await asyncio.sleep(0.02)

    async def _adopt_turn(self, state: CodexSessionState, turn_id: str) -> None:
        """Stream a turn the server opened. The stream of the turn it follows gets
        a bounded wait to end first, so its events stay ahead of this turn's; one
        that ends later leaves this turn alone (see ``_end_turn``)."""
        await self._await_stream_end(state)
        state.active_turn_id = turn_id
        state.stream_task = asyncio.create_task(self._stream_turn(state, turn_id))

    @staticmethod
    async def _await_stream_end(state: CodexSessionState) -> None:
        previous = state.stream_task
        if previous is not None and not previous.done():
            with suppress(Exception):
                await asyncio.wait_for(
                    asyncio.shield(previous), _STREAM_END_WAIT_SECONDS
                )

    async def set_model(self, session_id: str, model: str | None) -> None:
        """Update the session's sticky model.

        Codex's protocol exposes model as a per-turn override that persists
        once set, so the actual swap lands on the next turn_start. Stored on
        the session state so subsequent turns and restores both pick it up.
        """
        state = self._require_session(session_id)
        state.model = model or None

    def session_model(self, session_id: str) -> str | None:
        state = self._sessions.get(session_id)
        return state.model if state is not None else None

    async def set_effort(self, session_id: str, effort: str | None) -> None:
        """Update the session's sticky reasoning effort.

        Same lifecycle as `set_model`: applied to the next `turn_start` and
        persisted on the session state so restores keep it.
        """
        state = self._require_session(session_id)
        state.effort = effort or None

    def session_effort(self, session_id: str) -> str | None:
        state = self._sessions.get(session_id)
        return state.effort if state is not None else None

    async def list_models(
        self,
        cwd: str = "~",
        client_factory_override: ClientFactory | None = None,
        include_hidden: bool = False,
    ) -> ModelListResponse:
        """Spawn a transient client to enumerate models for this backend.

        Codex's model_list is auth/account-scoped, so we ask the live backend
        instead of mirroring a static table. The transient client is closed
        immediately after — discovery is rare enough that the spawn cost
        (~200-500ms) is acceptable, and reusing a long-lived client risks
        racing with active sessions on the same transport.
        """
        factory = client_factory_override or self._client_factory
        client = factory(cwd, lambda method, params: {"decision": "decline"})
        try:
            await asyncio.to_thread(client.start)
            await asyncio.to_thread(client.initialize)
            return await asyncio.to_thread(client.model_list, include_hidden)
        finally:
            with suppress(Exception):
                await asyncio.to_thread(client.close)

    async def respond_to_approval(
        self,
        session_id: str,
        decision: str,
        text: str | None = None,
        approval_id: str | None = None,
    ) -> bool:
        state = self._require_session(session_id)
        pending = state.pending_approval
        if pending is None or (
            approval_id is not None and approval_id != pending.approval_id
        ):
            return False
        pending.response = {"decision": self._map_decision(decision)}
        state.pending_approval = None
        pending.event.set()
        return True

    def has_pending_approval(self, session_id: str) -> bool:
        state = self._sessions.get(session_id)
        return bool(state and state.pending_approval is not None)

    def pending_approval_ids(self, session_id: str) -> tuple[str, ...]:
        state = self._sessions.get(session_id)
        if state is None or state.pending_approval is None:
            return ()
        return (state.pending_approval.approval_id,)

    async def shutdown(self) -> None:
        for session_id in list(self._sessions.keys()):
            await self.terminate_session(session_id)

    async def terminate_session(self, session_id: str) -> bool:
        if starting := self._starting.get(session_id):
            starting.set()
        return await self._close_session(session_id)

    async def _close_session(self, session_id: str) -> bool:
        state = self._sessions.pop(session_id, None)
        if state is None:
            return False
        if state.rate_limit_refresh_task is not None:
            await cancel_and_wait(state.rate_limit_refresh_task)
        if state.pending_approval is not None:
            state.pending_approval.response = {"decision": "decline"}
            state.pending_approval.event.set()
        # Close the client first. The streaming task is parked in an
        # uncancellable `asyncio.to_thread(next_*_notification)`, so
        # `await stream_task` cannot proceed until the blocking thread returns.
        # Closing the transport drops EOF on the codex stdio pipes, which fails
        # every pending notification read and makes the cancel observable.
        try:
            await asyncio.to_thread(state.client.close)
        except Exception:  # noqa: BLE001
            log.exception("codex client close failed", extra={"session_id": session_id})
        # Closing the client also fails any report read still waiting.
        state.report_reader.shutdown(wait=False, cancel_futures=True)
        # The pump thread exits on its own: closing the client fails its read.
        if state.stream_task is not None:
            with suppress(Exception):
                await cancel_and_wait(state.stream_task)
        return True

    async def _stream_turn(self, state: CodexSessionState, turn_id: str) -> None:
        # One note per consecutive run of retryable errors; any other
        # notification ends the run.
        in_retry_streak = False
        # The latest turn diff, stored once when the turn ends: each update
        # carries the whole diff again.
        diff: dict[str, Any] | None = None
        try:
            while True:
                notification = await asyncio.to_thread(
                    state.client.next_turn_notification, turn_id
                )
                method = notification.method
                payload = payload_to_dict(notification.payload)
                if method == "error" and is_retryable_error(payload):
                    if in_retry_streak:
                        log.debug(
                            "codex retry suppressed: %s",
                            error_text(payload),
                            extra={"session_id": state.session_id},
                        )
                        continue
                    in_retry_streak = True
                else:
                    in_retry_streak = False
                if method == TURN_DIFF_METHOD:
                    diff = payload
                    continue
                if method == "thread/tokenUsage/updated":
                    snapshot = _context_usage_snapshot_from_thread_token_usage(payload)
                    if snapshot is not None:
                        await self._publish_context_usage(state, snapshot)
                        await self._publish_token_usage(state, turn_id, snapshot)
                    continue
                if method == "turn/plan/updated":
                    # Synthesize a todo_list item so the generic metadata path
                    # emits a canonical todo event (rendered in the shared
                    # dock/card). Keying the item by turnId collapses successive
                    # plan updates within a turn into one evolving card.
                    payload["item"] = {
                        "type": "todo_list",
                        "id": payload.get("turnId"),
                        "items": plan_todo_items(payload.get("plan")),
                    }
                if method == "turn/completed":
                    # Ahead of the idle status, which releases held messages.
                    await self._store_turn_diff(state, diff)
                    diff = None
                await self._emit_notification(state, method, payload, settle=True)
                if method == "turn/completed":
                    _end_turn(state)
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _end_turn(state)
            log.exception(
                "codex stream failed",
                extra={"session_id": state.session_id, "thread_id": state.thread_id},
            )
            await self._store_turn_diff(state, diff)
            diff = None
            await self._emit_event(
                state.session_id,
                EventKind.SYSTEM_NOTE,
                f"Codex app-server stream failed: {exc}",
                {"status": SessionStatus.ERROR},
                SessionStatus.ERROR,
            )
        finally:
            # A terminate cancels a turn that has reported no end.
            await self._store_turn_diff(state, diff)
            with suppress(Exception):
                state.client.unregister_turn_notifications(turn_id)

    async def _prepare_subagent_item(
        self, state: CodexSessionState, method: str, payload: dict[str, Any]
    ) -> bool:
        """Attach a finished subagent's report to its activity item. False
        drops an activity item that belongs to another thread."""
        item = extract_item(payload) if "item" in payload else None
        if not isinstance(item, dict) or item.get("type") != SUBAGENT_ITEM_TYPE:
            return True
        thread_id = payload.get("threadId")
        if isinstance(thread_id, str) and thread_id != state.thread_id:
            return False
        source = report_source(item) if method == "item/completed" else None
        if source is not None:
            report = await self._read_subagent_report(state, source)
            no_spill_reason = (
                None if self._task_output_capture_enabled else CAPTURE_DISABLED
            )
            payload["item"] = with_report(item, SubagentReport(report, no_spill_reason))
        return True

    async def _read_subagent_report(
        self, state: CodexSessionState, source: ReportSource
    ) -> str | None:
        if state.stuck_report_reads:
            return None
        # Not under request_lock: responses route by request id, so the read
        # never holds up a steer or interrupt sent meanwhile.
        try:
            return await read_report_within_deadline(
                state.report_reader, state.client, source, state.session_id
            )
        except ReportReadTimeout as timeout:
            if timeout.running is not None:
                loop = asyncio.get_running_loop()
                state.stuck_report_reads += 1
                timeout.running.add_done_callback(
                    lambda _: _call_soon(loop, _release_stuck_read, state)
                )
            return None

    def _pump_notifications(
        self, state: CodexSessionState, loop: asyncio.AbstractEventLoop
    ) -> None:
        """Drain notifications that carry no turn id (warnings, config and
        deprecation notices, thread state), plus late ones for an ended turn
        (a subagent finishing after its parent's turn). They never change
        session status.

        Runs on its own thread for the client's lifetime, so an idle session
        never holds a worker of the event loop's shared pool.
        """
        while True:
            try:
                notification = state.client.next_notification()
            except Exception:  # noqa: BLE001
                # The client closed; every pending read fails the same way.
                return
            payload = payload_to_dict(notification.payload)
            thread_id = payload.get("threadId")
            if isinstance(thread_id, str) and thread_id != state.thread_id:
                continue
            try:
                # Waiting for each emit keeps the notifications in order.
                asyncio.run_coroutine_threadsafe(
                    self._emit_notification(
                        state, notification.method, payload, settle=False
                    ),
                    loop,
                ).result()
            except RuntimeError:
                if loop.is_closed():
                    return
                log.exception(
                    "codex notification pump failed to emit %s",
                    notification.method,
                    extra={"session_id": state.session_id},
                )
            except (Exception, concurrent.futures.CancelledError):  # noqa: BLE001
                log.exception(
                    "codex notification pump failed to emit %s",
                    notification.method,
                    extra={"session_id": state.session_id},
                )

    async def _emit_notification(
        self,
        state: CodexSessionState,
        method: str,
        payload: dict[str, Any],
        *,
        settle: bool,
    ) -> None:
        """Emit one notification, then report the item it completed, so a merge
        sees every event of it. A completion may emit no event."""
        await self._emit_rendered(state, method, payload, settle=settle)
        if method != "item/completed" or self._finish_item is None:
            return
        item_id = extract_item_id(payload)
        if item_id is not None:
            self._finish_item(state.session_id, item_id)

    async def _store_turn_diff(
        self, state: CodexSessionState, diff: dict[str, Any] | None
    ) -> None:
        """Store the diff of a turn that is ending, if it made one. The note
        carries no status: the turn may have failed."""
        if diff is None:
            return
        try:
            await self._emit_rendered(state, TURN_DIFF_METHOD, diff, settle=False)
        except Exception:
            log.exception(
                "codex turn diff not stored", extra={"session_id": state.session_id}
            )

    async def _emit_rendered(
        self,
        state: CodexSessionState,
        method: str,
        payload: dict[str, Any],
        *,
        settle: bool,
    ) -> None:
        """Render one notification through the registry and emit it.

        ``settle`` is false for turn-less notifications, which emit with no
        status so they leave the session's status as stored.
        """
        if not is_known_method(method):
            self._log_unknown_method(state, method, payload)
            return
        if not await self._prepare_subagent_item(state, method, payload):
            return
        rendered = render_notification(method, payload)
        if rendered is None or not rendered.emits:
            return
        if rendered.log_once and method not in state.logged_methods:
            state.logged_methods.add(method)
            log.warning(
                "codex %s: %s",
                method,
                rendered.text,
                extra={"session_id": state.session_id},
            )
        kind = rendered.kind
        status: SessionStatus | None = rendered.status
        diff_preview = diff_preview_for_notification(method, payload)
        if method == TURN_DIFF_METHOD:
            # The preview carries the diff; the payload would be a second copy.
            payload = {key: value for key, value in payload.items() if key != "diff"}
        metadata: dict[str, Any] = {
            "method": method,
            "payload": payload,
            **preview_to_metadata(diff_preview),
        }
        item_id = extract_item_id(payload)
        if item_id is not None:
            metadata["item_id"] = item_id
            if diff_preview is not None:
                state.file_diff_previews[item_id] = diff_preview
        item = extract_item(payload) if "item" in payload else None
        if isinstance(item, dict):
            # Store the unwrapped item (not the {"root": {...}} form) so
            # downstream consumers don't each re-implement the unwrap.
            payload["item"] = persisted_item(item)
            item_type = item.get("type")
            if isinstance(item_type, str) and item_type:
                metadata["item_type"] = item_type
            tool_name = extract_tool_name(item_type, item)
            if tool_name:
                metadata["tool_name"] = tool_name
            if method == "item/completed":
                set_completed_outcome(metadata, item_type, item)
            plan_envelope = plan_metadata_for_item(item)
            if plan_envelope is not None:
                metadata["plan"] = plan_envelope
            apply_async_question(metadata, item)
        metadata.update(rendered.metadata)
        item_id = metadata.get("item_id")
        # A viewed image is only a path on the item: read the file as the view
        # completes, while it still holds what the agent saw.
        if (
            method == "item/completed"
            and isinstance(item, dict)
            and item.get("type") == "imageView"
            and isinstance(item.get("path"), str)
        ):
            metadata["capture_host_pictures"] = [item["path"]]
        self._mark_user_shell(state, method, item, item_id, metadata)
        if kind == EventKind.TOOL_RESULT and method in TOOL_RESULT_DELTA_METHODS:
            if isinstance(item_id, str):
                state.streamed_tool_result_ids.add(item_id)
        if method in REASONING_DELTA_METHODS and isinstance(item_id, str):
            state.streamed_reasoning_ids.add(item_id)
        if method == "item/completed" and item_id is not None:
            if (
                kind == EventKind.TOOL_RESULT
                and item_id in state.streamed_tool_result_ids
                and diff_preview is None
                and "is_error" not in metadata
            ):
                # An outcome-bearing completed is kept so telemetry can
                # resolve the streamed call; the frontend merges it into the
                # delta by item_id.
                return
            if (
                metadata.get("item_kind") == REASONING_ITEM_KIND
                and item_id in state.streamed_reasoning_ids
            ):
                return
        if status is not None and settle:
            metadata["status"] = status
        await self._emit_event(
            state.session_id, kind, rendered.text, metadata, status if settle else None
        )

    @staticmethod
    def _mark_user_shell(
        state: CodexSessionState,
        method: str,
        item: Any,
        item_id: Any,
        metadata: dict[str, Any],
    ) -> None:
        """Follow a command the human ran from its start to its end, so its output
        deltas, which name no source, carry the same markers as its call and
        result."""
        if not isinstance(item_id, str):
            return
        if isinstance(item, dict) and is_user_shell(item):
            if method == "item/started":
                state.user_shell_item_ids.add(item_id)
                state.user_shell_started += 1
            elif method == "item/completed":
                state.user_shell_item_ids.discard(item_id)
        elif method == COMMAND_OUTPUT_DELTA and item_id in state.user_shell_item_ids:
            _, markers = user_shell_result(item_id, "", method, ended=False)
            metadata.update(markers)

    def _log_unknown_method(
        self, state: CodexSessionState, method: str, payload: dict[str, Any]
    ) -> None:
        if method in state.unknown_methods_logged:
            return
        state.unknown_methods_logged.add(method)
        log.warning(
            "codex notification %s has no registry entry (keys: %s)",
            method,
            ", ".join(sorted(payload)),
            extra={"session_id": state.session_id},
        )

    async def _call_client(
        self, state: CodexSessionState, func: Callable[..., Any], *args: Any
    ) -> Any:
        async with state.request_lock:
            return await asyncio.to_thread(func, *args)

    async def _publish_context_usage(
        self, state: CodexSessionState, snapshot: SessionContextUsage
    ) -> None:
        # Key on the breakdown too, so a same-total/different-split turn refreshes.
        signature = (
            snapshot.used_tokens,
            snapshot.context_window_tokens,
            tuple(sorted(snapshot.breakdown.items())),
        )
        if state.context_usage_signature == signature:
            return
        state.context_usage_signature = signature
        if self._on_session_update is None:
            return
        await self._on_session_update(
            state.session_id,
            {"context_usage": snapshot.model_dump(mode="json")},
            True,
        )

    async def _publish_token_usage(
        self,
        state: CodexSessionState,
        turn_id: str,
        snapshot: SessionContextUsage,
    ) -> None:
        if self._on_token_usage is None:
            return
        record = codex_token_usage_record(
            turn_id, snapshot, model=state.model, effort=state.effort
        )
        if record is None:
            return
        await self._on_token_usage(state.session_id, record, True)

    async def _refresh_rate_limit_usage_loop(
        self, state: CodexSessionState, *, refresh_interval_seconds: float
    ) -> None:
        try:
            while state.session_id in self._sessions:
                await self._refresh_rate_limit_usage(state)
                await asyncio.sleep(refresh_interval_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception(
                "codex rate-limit refresh loop failed",
                extra={"session_id": state.session_id},
            )

    async def _refresh_rate_limit_usage(self, state: CodexSessionState) -> None:
        probe = state.rate_limit_probe
        if probe is None:
            return
        try:
            snapshot = await probe()
        except Exception:  # noqa: BLE001
            log.exception(
                "codex rate-limit probe failed",
                extra={"session_id": state.session_id},
            )
            return
        if snapshot is None:
            return
        await self._publish_rate_limit_usage(state, snapshot)

    async def _publish_rate_limit_usage(
        self, state: CodexSessionState, snapshot: SessionRateLimitUsage
    ) -> None:
        signature = json.dumps(snapshot.model_dump(mode="json"), sort_keys=True)
        if state.rate_limit_usage_signature == signature:
            return
        state.rate_limit_usage_signature = signature
        state.rate_limit_usage_snapshot = snapshot
        if self._on_session_update is None:
            return
        await self._on_session_update(
            state.session_id,
            {"rate_limit_usage": snapshot.model_dump(mode="json")},
            True,
        )

    def _require_session(self, session_id: str) -> CodexSessionState:
        try:
            return self._sessions[session_id]
        except KeyError as exc:
            raise RuntimeError(f"codex session not active: {session_id}") from exc

    def _map_decision(self, decision: str) -> str:
        lowered = decision.strip()
        if lowered in {"approve", "accept", "yes", "y"}:
            return "accept"
        if lowered in {"approve_session", "acceptForSession"}:
            return "acceptForSession"
        if lowered in {"cancel"}:
            return "cancel"
        return "decline"


def _close_detached(client: CodexClient) -> None:
    """Close ``client`` off the executor: the SDK waits without a timeout, and
    abandoned waits can fill the pool."""
    threading.Thread(target=client.close, daemon=True).start()


def _release_stuck_read(state: CodexSessionState) -> None:
    state.stuck_report_reads -= 1


def _call_soon(
    loop: asyncio.AbstractEventLoop, callback: Callable[..., None], *args: Any
) -> None:
    with suppress(RuntimeError):
        # The loop has closed; there is nothing left to update.
        loop.call_soon_threadsafe(callback, *args)


def _end_compaction(state: CodexSessionState) -> None:
    """Release a compaction that never reached its turn."""
    state.compacting = False
    state.interrupt_pending = False
    if state.stream_task is asyncio.current_task():
        state.stream_task = None


def _end_turn(state: CodexSessionState) -> None:
    """End the turn a stream followed. A stream that ends after another took the
    state over leaves it alone."""
    if (
        state.stream_task is not None
        and state.stream_task is not asyncio.current_task()
    ):
        return
    state.active_turn_id = None
    state.stream_task = None
    state.compacting = False
    state.interrupt_pending = False
    state.streamed_tool_result_ids.clear()
    state.streamed_reasoning_ids.clear()
    state.file_diff_previews.clear()


def _context_usage_snapshot_from_thread_token_usage(
    payload: dict[str, Any],
) -> SessionContextUsage | None:
    token_usage = payload.get("tokenUsage") or payload.get("token_usage")
    if not isinstance(token_usage, dict):
        return None

    last = token_usage.get("last")
    if not isinstance(last, dict):
        return None

    used_tokens = _positive_int(last.get("totalTokens"))
    if used_tokens is None:
        return None

    context_window_tokens = _positive_int(token_usage.get("modelContextWindow"))
    breakdown = {
        key: value
        for key, value in {
            "input_tokens": _positive_int(last.get("inputTokens")),
            "cached_input_tokens": _positive_int(last.get("cachedInputTokens")),
            "output_tokens": _positive_int(last.get("outputTokens")),
            "reasoning_output_tokens": _positive_int(last.get("reasoningOutputTokens")),
        }.items()
        if value is not None
    }
    return SessionContextUsage(
        used_tokens=used_tokens,
        context_window_tokens=context_window_tokens,
        updated_at=datetime.now(UTC),
        source="codex",
        breakdown=breakdown,
    )


def codex_token_usage_record(
    record_id: str,
    snapshot: SessionContextUsage,
    *,
    model: str | None = None,
    effort: str | None = None,
) -> TokenUsageRecord | None:
    """Per-turn ledger record from a Codex usage snapshot; ``None`` for an empty
    ``record_id`` (the native turn id).

    Codex categories overlap (cached input ⊆ input), so the grand total is the
    provider's ``totalTokens`` (the snapshot's ``used_tokens``), not their sum.
    ``model``/``effort`` are the resolved values in effect for this turn
    (telemetry's "actual model at turn time"); callers pass ``None`` when they
    can't be resolved, never a guess.
    """
    if not record_id:
        return None
    return TokenUsageRecord(
        record_id=record_id,
        source=snapshot.source,
        observed_at=snapshot.updated_at,
        totals=dict(snapshot.breakdown),
        display_total_tokens=snapshot.used_tokens or None,
        model=model,
        effort=effort,
    )


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float) and value.is_integer():
        int_value = int(value)
        return int_value if int_value > 0 else None
    return None
