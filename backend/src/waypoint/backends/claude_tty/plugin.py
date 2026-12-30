"""Claude TUI / Emulated transport plugin (claude_tty).

Drives the interactive Claude Code TUI (``claude``) instead of ``claude -p``
(stream-json mode).  The TUI path is exempt from the API rate limit applied to
``claude -p``, making it the preferred transport for autonomous Claude Code sessions.

This is the ``claude_code`` agent driven over a tty-tail transport rather
than the structured ``claude -p`` adapter. It is a session shaped as an
(agent, transport) pair: the plugin **composes** rather than reimplements
both halves —

- Agent half: a ``ClaudeCodePlugin`` instance (``self._claude``) supplies the
  claude knowledge — permission-mode catalogue, effort-swap note, the
  account rate-limit probe, and the conversation-file lookup. It is never
  ``setup()``, so no structured SDK adapter is built.
- Transport half: a ``TmuxPlugin`` instance (``self._tmux``) supplies the
  shared pane-wrapper infrastructure — session teardown plus the rate-limit
  refresh watcher.

Output is read by a transcript tailer over ``~/.claude/projects/<cwd>/
<uuid>.jsonl`` and normalized into the canonical event stream, so
``is_structured=True`` and the frontend renders structured events.
"""

import asyncio
import json
import logging
import posixpath
import shutil
import uuid
from collections.abc import Callable, Coroutine, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Self

from fastapi import HTTPException, status
from pydantic import BaseModel, Field, model_validator

from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.backends.base import (
    ForkPlan,
    PaneTypingSpec,
    TerminalAppearance,
    config_dir_for,
)
from waypoint.backends.capabilities import BackendCapabilities, ModelSource
from waypoint.backends.claude_code import forking
from waypoint.backends.claude_code import side_question as _sq
from waypoint.backends.claude_code.adapter import (
    rebase_claude_context_usage,
    seed_context_usage_from_transcript,
)
from waypoint.backends.claude_code.commands import list_claude_command_completions
from waypoint.backends.claude_code.history import (
    read_local_claude_history,
    read_local_claude_token_usage_history,
)
from waypoint.backends.claude_code.model_fallback import model_label
from waypoint.backends.claude_code.models import (
    CLAUDE_EFFORT_LEVELS,
    DEFAULT_CLAUDE_MODELS,
    ClaudeContextWindowResolver,
    claude_context_window_for_model,
    claude_default_model_id,
    make_context_window_resolver,
    resolve_import_model_id,
)
from waypoint.backends.claude_code.normalize import split_result_pictures
from waypoint.backends.claude_code.plugin import (
    ClaudeCodePlugin,
    ClaudeCodePluginConfig,
    log_extra_model_overrides,
    offered_claude_models,
    raise_for_unsupported_selection,
)
from waypoint.backends.claude_code.schemas import (
    ClaudeThreadImportRequest,
    ClaudeThreadSummary,
)
from waypoint.backends.claude_code.session_folder import (
    carried_launch_cwd,
    folder_fields,
    launch_folder,
    leave_removed_folder,
    note_removed_folder,
    relaunch_folder,
)
from waypoint.backends.claude_code.thread_copies import (
    CopyRead,
    CopyWatch,
    Hop,
    LiveCopySource,
    OwnedThreads,
    newest_copy_hops,
    process_hops,
)
from waypoint.backends.claude_code.threads import (
    ClaudeThreadInfo,
    find_local_claude_thread,
    list_local_claude_threads,
    local_claude_thread_artifacts,
)
from waypoint.backends.claude_code.turn_boundaries import ExpectedInterrupt
from waypoint.backends.claude_code.version import (
    detect_claude_cli_version,
    probe_remote_claude_cli_version,
)
from waypoint.backends.claude_tty import model_dialog, model_picker, pane_dialog
from waypoint.backends.claude_tty.approval_hook import (
    HOOK_STATE_KEY,
    PLUGIN_ARG,
    PLUGIN_CLI_VERSION,
    LaunchHook,
    hook_location,
    install,
)
from waypoint.backends.claude_tty.byte_source import (
    ClaudeTranscriptSource,
    LocalTranscriptByteSource,
    RemoteClaudeTranscriptByteSource,
    find_local_transcript,
    resolve_remote_config_root,
)
from waypoint.backends.claude_tty.dialog_watch import (
    UNCONFIRMED_REPLY_NOTE,
    PendingTtyApproval,
)
from waypoint.backends.claude_tty.tailer import TranscriptTailer
from waypoint.backends.completions import static_slash_completions
from waypoint.backends.pictures import PictureSplit
from waypoint.backends.plugin_config import PluginConfig, PluginLaunchTargetConfig
from waypoint.backends.tmux.adapter import TmuxError
from waypoint.backends.tmux.plugin import TmuxPlugin
from waypoint.backends.transcript_fs_remote import RemoteTranscriptFilesystem
from waypoint.backends.transcripts import TranscriptUnavailableError
from waypoint.fork_points import CONVERSATION_FROM_KEY, carried_state
from waypoint.git_meta import GitMeta
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.questions import QuestionDecline, QuestionLiveness
from waypoint.schemas import (
    BackendModelOption,
    CommandCompletion,
    CompletionDispatch,
    EventRecord,
    ForkEnd,
    ForkFromCompaction,
    ForkFromMessage,
    ForkOptions,
    SessionContextUsage,
    SessionCreateRequest,
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
    find_model_option,
)
from waypoint.transports.base import TransportAdapter

if TYPE_CHECKING:
    from waypoint.backends.claude_tty.transport import ClaudeTtyTransport
    from waypoint.backends.context_usage_source import ContextUsageSource
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.claude_tty")

# How long removing an SSH session's hook folder may take.
_REMOVE_TIMEOUT_SECONDS = 8.0
# Deleted sessions' hooks removed at once. A host that doesn't answer holds a
# thread of the pool every session's reads share.
_DELETED_REMOVALS_AT_ONCE = 2

# Sentinel distinguishing "argument not passed" from "explicitly set to None"
# in the control-swap helper, so a caller can clear a flag (effort=None) while
# the unspecified flags keep the session's current value.
_UNSET: Any = object()
# The ``--model`` value that names Claude's default model.
_DEFAULT_MODEL_ARG = "default"

# The age window covers the send's pane-ready and submit-confirm waits, which
# run before the lookup starts.
_CLEAR_SUCCESSOR_MAX_AGE_SECONDS = 120.0
_CLEAR_LOOKUP_DEADLINE_SECONDS = 5.0
_CLEAR_LOOKUP_INTERVAL_SECONDS = 0.5
# How long a cancel waits for a tailer that started on a copy to read it.
_CANCEL_GRACE_SECONDS = 10.0

# CLI flags Waypoint owns; users may not smuggle them in through custom args.
_RESERVED_CLI_FLAGS = frozenset(
    {
        "--session-id",
        "--resume",
        "--fork-session",
        "--model",
        "--effort",
        "--permission-mode",
    }
)


class ClaudeTtyPluginConfig(PluginConfig):
    """Configuration for the claude_tty plugin.

    Shares the same static model catalogue as claude_code; no runtime
    model/list RPC is available for Claude.
    """

    models: list[BackendModelOption] = Field(
        default_factory=lambda: list(DEFAULT_CLAUDE_MODELS)
    )
    # Appended to the version-gated catalogue; honored identically to claude_code.
    extra_models: list[BackendModelOption] = Field(default_factory=list)
    default_model_id: str | None = Field(default_factory=claude_default_model_id)
    default_effort: str | None = None
    # After Claude's safeguards switch a session's model, switch it back through
    # the ``/model`` selector when it is idle.
    auto_switch_back: bool = False

    @model_validator(mode="after")
    def _warn_extra_model_overrides(self) -> Self:
        log_extra_model_overrides(self.extra_models)
        return self


def _boundary_lookup(
    source: ClaudeTranscriptSource, known: int | None
) -> Callable[[], int | None]:
    """Where a copy's own records start: what the lookup that found it saw, else
    the source's own search."""
    return source.copy_boundary if known is None else lambda: known


async def _note_copy(runtime: "SessionRuntime", session_id: str, tip: str) -> None:
    await runtime._record_system_event(
        session_id,
        f"Claude moved this session to a copy of its conversation (thread {tip})",
    )


class ClaudeTtyPlugin:
    id = "claude_tty"
    transport_id = "claude_tty"
    compact_command = ClaudeCodePlugin.compact_command
    compaction_note = ClaudeCodePlugin.compaction_note
    compact_takes_focus = ClaudeCodePlugin.compact_takes_focus
    self_compact_allow_rule = ClaudeCodePlugin.self_compact_allow_rule
    # The Claude agent composed over a single tty-tail transport; it pairs
    # with nothing else.
    supported_transports = ("claude_tty",)
    default_transport = "claude_tty"
    label = "Claude TUI"
    import_request_schema: type[BaseModel] | None = ClaudeThreadImportRequest
    config_schema: type[PluginConfig] = ClaudeTtyPluginConfig
    launch_target_schema: type[PluginLaunchTargetConfig] = PluginLaunchTargetConfig
    extra_env = {"CLAUDE_CODE_NO_FLICKER": "1"}
    default_env = ClaudeCodePlugin.default_env
    question_parks_turn = False
    # Catalogues are the claude agent's, sourced from its capabilities so the
    # two backends can't drift; the flags below are this transport's own.
    capabilities = BackendCapabilities(
        is_structured=True,
        supports_resume=True,
        supports_reattach_after_exit=True,
        supports_fork=True,
        fork_keeps=("through", "from", "compaction"),
        supports_attachments=True,
        # Every control swap respawns the pane with `--resume <thread>` and the
        # rebuilt flags, interrupting a running turn.
        supports_set_model_inline=False,
        supports_set_model_with_restart=True,
        supports_set_effort_inline=False,
        supports_set_effort_with_restart=True,
        supports_set_permission_mode_inline=False,
        supports_set_permission_mode_with_restart=True,
        settings_change_interrupts_turn=True,
        supports_launch_settings_with_restart=True,
        supports_custom_cli_args=True,
        supports_thread_discovery=True,
        supports_thread_import=True,
        supports_thread_import_model=True,
        effort_levels=ClaudeCodePlugin.capabilities.effort_levels,
        model_source=ModelSource.STATIC,
        permission_modes=ClaudeCodePlugin.capabilities.permission_modes,
        slash_commands=ClaudeCodePlugin.capabilities.slash_commands,
        # Agent-axis fields sourced from the wrapped claude_code agent so the
        # two backends can't drift on the config-dir/thread-store contract.
        config_dir_env_var=ClaudeCodePlugin.capabilities.config_dir_env_var,
        native_thread_store=ClaudeCodePlugin.capabilities.native_thread_store,
        badges={"glyph": "C", "color": "#a78bfa"},
        has_terminal_pane=True,
        terminal_interactive=False,
        # The pane stays read-only for typing (structured chat is the input
        # surface), but accepts injected key-bar chips and scroll-wheel events
        # so the user can drive the TUI through unexpected dialogs and scroll
        # its history.
        terminal_key_injection=True,
        terminal_resizable=False,
        supports_shell_commands=True,
        supports_switch_back_in_place=True,
        cli_binary="claude",
        target_aliases=("claude_tty",),
    )

    def __init__(self) -> None:
        # Compose the two halves of the session. The claude_code instance is
        # the agent (catalogues, probe, conversation lookup) and is never
        # ``setup()`` — claude_tty drives the CLI through tmux, not the SDK
        # adapter. The tmux instance is the shared pane-wrapper transport.
        self._claude = ClaudeCodePlugin()
        self._tmux = TmuxPlugin()
        self._tailers: dict[str, _TailerRun] = {}
        # Session id -> its automatic switch back, while one runs.
        self._switch_backs: dict[str, asyncio.Task[None]] = {}
        # Set while the runtime shuts down, when no switch back may start.
        self._stopping = False
        # Session id -> the text of a send whose submit was not confirmed there.
        self.unsubmitted: dict[str, str] = {}
        self._pending_approvals: dict[str, PendingTtyApproval] = {}
        # Hook removals still running for deleted sessions.
        self._removals: set[asyncio.Task[None]] = set()
        self._removal_slots = asyncio.Semaphore(_DELETED_REMOVALS_AT_ONCE)
        # Resolver from this transport's own config, used only by the
        # backend=claude_tty rebase hook (the sole path with no runtime handle to
        # read the session's agent config). The per-session tailer/seed/import
        # paths build from the driven agent's config via
        # _context_window_resolver_for instead.
        self._context_window_resolver: ClaudeContextWindowResolver = (
            claude_context_window_for_model
        )

    def transport_view(self, runtime: "SessionRuntime") -> TransportAdapter:
        from waypoint.backends.claude_tty.transport import ClaudeTtyTransport

        return ClaudeTtyTransport(runtime, self)

    # ── Composed transport infrastructure (tmux pane wrapper) ────────────────

    def setup(self, runtime: "SessionRuntime") -> None:
        # The plugin outlives a runtime that has shut down.
        self._stopping = False
        config = self._config(runtime)
        self._context_window_resolver = make_context_window_resolver(
            config.models, config.extra_models
        )

    def _context_window_resolver_for(
        self, runtime: "SessionRuntime", backend_id: str
    ) -> ClaudeContextWindowResolver:
        """Resolver built from the driven session's AGENT config, not this
        transport's own.

        ``claude_tty`` is a transport that also drives the ``claude_code``
        agent, and the custom-model catalogue (with its ``context_window``)
        lives under the agent's config block. Resolve from ``backend_id``'s
        config so a claude_code session over this transport honors the same
        windows its own catalogue advertises; a standalone ``backend=claude_tty``
        session reads the claude_tty block identically.
        """
        config = runtime.settings.plugin_config(backend_id)
        if isinstance(config, (ClaudeCodePluginConfig, ClaudeTtyPluginConfig)):
            return make_context_window_resolver(config.models, config.extra_models)
        return claude_context_window_for_model

    async def start_background_tasks(self, runtime: "SessionRuntime") -> None:
        # claude_code's recovery sweep only covers its own backend id, so legacy
        # backend=claude_tty rows (this alias) would be skipped. Recover ours via
        # the shared Claude one-shot machinery, scoped to this backend id.
        await _sq.recover_pending_side_questions(
            runtime, self._claude, backend_ids={self.id}
        )

    async def shutdown(self, runtime: "SessionRuntime") -> None:
        self._stopping = True
        for task in list(self._switch_backs.values()):
            await cancel_and_wait(task)
        self._switch_backs.clear()

    def create_context_usage_source(
        self, session: SessionRecord, runtime: "SessionRuntime"
    ) -> "ContextUsageSource | None":
        return None

    def rebase_context_usage(
        self, session: SessionRecord, *, model: str | None = None
    ) -> SessionContextUsage | None:
        # ContextUsageRebasing for backend=claude_tty rows (dispatched on the
        # agent id, which is this alias — not claude_code). Shares the pure
        # rebaser with the native transport so a model/transport swap refreshes
        # the window from the configured custom capacity here too. This hook has
        # no runtime handle, but it only ever fires for backend=claude_tty, whose
        # config is exactly what the setup-cached resolver holds.
        return rebase_claude_context_usage(
            session,
            model=model,
            context_window_resolver=self._context_window_resolver,
        )

    def register_routes(self, app: Any, context: Any) -> None:
        return None

    def native_thread_id(self, session: SessionRecord) -> str | None:
        return self._tmux.native_thread_id(session)

    def native_thread_artifacts(
        self, session: SessionRecord, config_dir: str | None = None
    ) -> list[Path]:
        # The native transcript is Claude's (projects JSONL); the agent owns
        # the config-dir/thread-store path logic, so delegate to it.
        return self._claude.native_thread_artifacts(session, config_dir)

    def native_thread_artifact_glob(self, session: SessionRecord) -> str | None:
        return self._claude.native_thread_artifact_glob(session)

    def pane_ready_for_input(self, pane_text: str) -> bool:
        return pane_dialog.composer_ready(pane_text)

    def pane_shows_blocking_dialog(self, pane_text: str) -> bool:
        return pane_dialog.shows_blocking_dialog(pane_text)

    def pane_typing_spec(self) -> PaneTypingSpec:
        return self._claude.pane_typing_spec()

    def confirm_pane_submit(self, pane_text: str, sent_text: str) -> bool:
        return self._claude.confirm_pane_submit(pane_text, sent_text)

    def pane_composer_holds_input(self, pane_text: str) -> bool:
        return self._claude.pane_composer_holds_input(pane_text)

    async def terminal_appearance(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> TerminalAppearance:
        # Delegate to the composed Claude agent so this tty-tail transport and
        # claude_code cannot drift on theme resolution.
        return await self._claude.terminal_appearance(runtime, session)

    def on_session_deleted(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        # A session that exited on its own was never terminated; for one that
        # was, this retries an SSH host that did not answer.
        async def remove() -> None:
            async with self._removal_slots:
                await self._remove_session_hooks(runtime, session)

        task = asyncio.create_task(remove())
        self._removals.add(task)
        task.add_done_callback(self._removals.discard)

    async def maybe_handle_input(
        self, runtime: "SessionRuntime", session: SessionRecord, request: Any
    ) -> SessionRecord | None:
        text = request.text.strip()
        if text == "/btw" or text.startswith("/btw "):
            question = text[len("/btw") :].strip()
            if question:
                await _sq.start_side_question(runtime, self._claude, session, question)
            return runtime.get_session(session.id)
        return None

    async def approve_plan(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        plan_item_id: str,
        decision: str,
        text: str | None,
    ) -> SessionRecord:
        return await self._tmux.approve_plan(
            runtime, session, plan_item_id, decision, text
        )

    async def post_approval(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        return None

    def _spawn_rate_limit_watcher(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        self._tmux._spawn_rate_limit_watcher(runtime, session)

    async def refresh_rate_limit_usage(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        await self._tmux.refresh_rate_limit_usage(runtime, session, force=True)

    # ── Composed agent knowledge (claude_code) ───────────────────────────────

    def is_available_for_managed_launch(self, runtime: "SessionRuntime") -> bool:
        return shutil.which("claude") is not None

    def remote_executable(self, launch_target: SshLaunchTargetConfig) -> str:
        return "claude"

    async def probe_account_rate_limit(
        self,
        runtime: "SessionRuntime",
        launch_target: SshLaunchTargetConfig | None,
        *,
        cwd: str | None = None,
        launch_env: dict[str, str] | None = None,
        force: bool = False,
    ) -> SessionRateLimitUsage | None:
        return await self._claude.probe_account_rate_limit(
            runtime, launch_target, cwd=cwd, launch_env=launch_env, force=force
        )

    def split_result_pictures(
        self, text: str, metadata: Mapping[str, Any]
    ) -> PictureSplit | None:
        # Sessions stored under the legacy ``claude_tty`` agent id ask here.
        return split_result_pictures(metadata)

    def validate_permission_mode(self, mode: str | None) -> str | None:
        if mode is None:
            return None
        if mode not in self._claude.permission_mode_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unknown permission mode for claude_tty: {mode!r}",
            )
        return mode

    def _config(self, runtime: "SessionRuntime") -> ClaudeTtyPluginConfig:
        config = runtime.settings.plugin_config(self.id)
        if not isinstance(config, ClaudeTtyPluginConfig):
            return ClaudeTtyPluginConfig()
        return config

    async def list_models(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None = None,
        include_hidden: bool = False,
        account_profile_id: str | None = None,
    ) -> dict[str, Any]:
        config = self._config(runtime)
        default_model = config.default_model_id
        launch_target = (
            runtime._find_launch_target(launch_target_id) if launch_target_id else None
        )
        models, _version = await asyncio.to_thread(
            offered_claude_models,
            config,
            self._claude.capabilities.cli_binary or "claude",
            launch_target,
        )
        options = [opt.model_dump(mode="json") for opt in models]
        default_model_id: str | None = None
        if default_model is None:
            for opt in models:
                if opt.is_default:
                    default_model_id = opt.id
                    break
        else:
            default_model_id = default_model
        default_option = find_model_option(models, default_model_id)
        return {
            "backend": self.id,
            "models": options,
            "default_model_id": default_model_id,
            "default_model_label": default_option.label if default_option else None,
            "default_effort": config.default_effort,
            "supports_free_text": True,
            "effort_levels": list(CLAUDE_EFFORT_LEVELS),
        }

    def validate_new_session_selection(
        self,
        runtime: "SessionRuntime",
        model: str | None,
        effort: str | None,
        launch_target_id: str | None,
    ) -> None:
        # Same agent as claude_code, so the same version-gated preflight
        # applies over the TUI transport.
        if effort is None:
            return None
        launch_target = (
            runtime._find_launch_target(launch_target_id) if launch_target_id else None
        )
        models, version = offered_claude_models(
            self._config(runtime),
            self._claude.capabilities.cli_binary or "claude",
            launch_target,
        )
        raise_for_unsupported_selection(models, version, model, effort)

    async def list_command_completions(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        *,
        trigger: str = "/",
        force_refresh: bool = False,
    ) -> list[CommandCompletion]:
        if trigger != "/":
            return []
        completions = static_slash_completions(self.id, self.capabilities)
        # /btw is a Waypoint-owned command; always add it
        completions.append(
            CommandCompletion(
                id="claude_tty:waypoint:btw",
                trigger="/",
                replacement="/btw ",
                name="btw",
                description="Ask a side-question without interrupting the session",
                kind="command",
                source="waypoint",
                dispatch=CompletionDispatch.PLAIN_TEXT,
                metadata={"builtin_command": "/btw"},
            )
        )
        # Custom commands and skills come from the same on-disk discovery
        # claude_code uses; both wrap the ``claude`` binary in the same cwd.
        launch_target = (
            runtime._find_launch_target(session.launch_target_id)
            if session.launch_target_id
            else None
        )
        claude_bin = (
            self.remote_executable(launch_target)
            if launch_target is not None
            else self.capabilities.cli_binary
        )
        if not claude_bin:
            return completions
        try:
            dynamic = await list_claude_command_completions(
                cwd=session.cwd,
                claude_bin=claude_bin,
                launch_target=launch_target,
                config_dir=self._config_dir(session),
            )
        except Exception:
            return completions
        seen = {f"{item.trigger}{item.name}" for item in completions}
        for item in dynamic:
            key = f"{item.trigger}{item.name}"
            if key not in seen:
                completions.append(item)
                seen.add(key)
        return completions

    def _config_dir_from_env(self, launch_env: dict[str, str]) -> str | None:
        """The CLAUDE_CONFIG_DIR override carried in a launch env, if any."""
        return config_dir_for(self._claude.capabilities, launch_env)

    def _config_dir(self, session: SessionRecord) -> str | None:
        """The session's CLAUDE_CONFIG_DIR override, if any.

        A session launched under (or switched to) an account profile carries
        its config dir in ``launch_env``; the resume-existence check and the
        transcript tailer must look there, not the default ~/.claude, or they
        read the wrong path — resuming into a fresh conversation, or tailing a
        file the CLI never writes so the session hangs in ``running``.
        """
        return self._config_dir_from_env(session.launch_env)

    async def _conversation_exists(
        self,
        thread_id: str,
        cwd: str,
        launch_target: SshLaunchTargetConfig | None,
        config_dir: str | None = None,
    ) -> bool:
        """Whether Claude has persisted ``thread_id`` to disk.

        claude_tty stores transcripts in the same ``projects`` tree
        claude_code uses, so the existence check defers to the composed
        claude_code agent's launch contract. ``config_dir`` scopes it to the
        session's (possibly profile-switched) CLAUDE_CONFIG_DIR.
        """
        return await self._claude.conversation_exists(
            thread_id, cwd, launch_target, config_dir
        )

    def auto_switch_back_enabled(self, runtime: "SessionRuntime") -> bool:
        return self._config(runtime).auto_switch_back

    async def cli_version(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> tuple[int, ...] | None:
        """The version of the ``claude`` the session runs, where it can be read."""
        return await asyncio.to_thread(
            detect_claude_cli_version,
            self._local_cli(runtime),
            runtime._find_launch_target(session.launch_target_id),
        )

    def start_switch_back(
        self, session_id: str, attempt: Callable[[], Coroutine[Any, Any, None]]
    ) -> None:
        """Run the session's automatic switch back as its own task, so the
        tailer keeps its status current meanwhile. One at a time."""
        if not self._stopping and session_id not in self._switch_backs:
            task = asyncio.create_task(attempt(), name=f"switch-back-{session_id}")
            task.add_done_callback(lambda _: self._switch_backs.pop(session_id, None))
            self._switch_backs[session_id] = task

    async def _pane_command(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        launch_args: list[str],
        launch_target: SshLaunchTargetConfig | None,
        cwd: str,
        launch_env: dict[str, str],
    ) -> "_PaneLaunch":
        """The command the session's pane runs, its approval hook written."""
        hook = await self._install_hook(
            runtime, session_id, launch_target, cwd, launch_env
        )
        args = self._with_switch_back_settings(runtime, launch_args, session_id)
        if hook is not None:
            # Beside any plugin and settings the session's own arguments name:
            # Claude merges their hooks with these.
            args = [*args, PLUGIN_ARG, hook.plugin_dir]
        command = runtime._command_for_backend(
            self.id,
            args,
            launch_target,
            cwd,
            allocate_tty=True,
            session_id=session_id,
            launch_env=launch_env,
        )
        return _PaneLaunch(command, hook.folder if hook else None)

    async def _install_hook(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        launch_target: SshLaunchTargetConfig | None,
        cwd: str,
        launch_env: dict[str, str],
    ) -> LaunchHook | None:
        """Write the launch's approval hook; None where the CLI can't take one
        or it can't be written, so the launch goes on without."""

        def write() -> LaunchHook:
            return install(
                *hook_location(runtime.settings.sessions_dir, session_id, launch_target)
            )

        if await self._takes_plugins(runtime, launch_target, cwd, launch_env):
            try:
                return await asyncio.to_thread(write)
            except (OSError, TranscriptUnavailableError):
                log.warning(
                    "could not write the approval hook",
                    extra={"session_id": session_id},
                    exc_info=True,
                )
        # An earlier launch's hook folder has no use once this one has none.
        await self._remove_hooks(runtime, session_id, launch_target)
        return None

    async def _takes_plugins(
        self,
        runtime: "SessionRuntime",
        launch_target: SshLaunchTargetConfig | None,
        cwd: str,
        launch_env: dict[str, str],
    ) -> bool:
        """Whether the session's ``claude`` can be given ``--plugin-dir``, which
        stops an older one from starting at all. A local CLI whose version can't
        be read is taken to be new; a remote one is not."""
        if launch_target is None:
            version = await asyncio.to_thread(
                detect_claude_cli_version, self._local_cli(runtime), None
            )
            return version is None or version >= PLUGIN_CLI_VERSION
        version = await asyncio.to_thread(
            probe_remote_claude_cli_version,
            launch_target,
            self.remote_executable(launch_target),
            cwd or launch_target.default_cwd,
            launch_env,
        )
        return version is not None and version >= PLUGIN_CLI_VERSION

    async def _remove_session_hooks(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Remove the session's hook folders, whichever of its launches wrote
        them."""
        launch_target = None
        if session.launch_target_id:
            launch_target = runtime._find_launch_target(session.launch_target_id)
            if launch_target is None:
                return
        await self._remove_hooks(runtime, session.id, launch_target)

    async def _remove_hooks(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        launch_target: SshLaunchTargetConfig | None,
    ) -> None:
        def remove() -> None:
            host, root = hook_location(
                runtime.settings.sessions_dir,
                session_id,
                launch_target,
                _REMOVE_TIMEOUT_SECONDS,
            )
            host.remove_tree(root)

        try:
            await asyncio.to_thread(remove)
        except (OSError, TranscriptUnavailableError):
            log.warning(
                "could not remove the approval hook",
                extra={"session_id": session_id},
                exc_info=True,
            )

    def _local_cli(self, runtime: "SessionRuntime") -> str:
        return (
            self._config(runtime).local_bin
            or self._claude.capabilities.cli_binary
            or "claude"
        )

    def _with_switch_back_settings(
        self, runtime: "SessionRuntime", launch_args: list[str], session_id: str
    ) -> list[str]:
        """``launch_args`` with the settings ``auto_switch_back`` needs. The
        stored launch args stay without them, so restarts do not pile them up."""
        if not self.auto_switch_back_enabled(runtime):
            return launch_args
        if any(arg.split("=", 1)[0] == "--settings" for arg in launch_args):
            log.warning(
                "auto_switch_back leaves the session's own --settings in place",
                extra={"session_id": session_id},
            )
            return launch_args
        # Has Claude's safeguards switch models without stopping to ask.
        settings: dict[str, Any] = {"switchModelsOnFlag": True}
        model = next(
            (v for flag, v in pairwise(launch_args) if flag == "--model"), None
        )
        # The ``/model`` selector always lists the aliases' models, and another
        # one only while it runs, so name the chosen one as a row of its own.
        if model is not None and model.startswith("claude-"):
            settings["env"] = {
                "ANTHROPIC_CUSTOM_MODEL_OPTION": model,
                "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME": model_label(
                    runtime, ClaudeCodePlugin.id, model
                ),
            }
        return [*launch_args, "--settings", json.dumps(settings, separators=(",", ":"))]

    # ── Session lifecycle ────────────────────────────────────────────────────

    def _start_tailer(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        thread_id: str,
        cwd: str,
        *,
        start_at_end: bool = False,
        config_dir: str | None = None,
        launch_target: SshLaunchTargetConfig | None = None,
        after: asyncio.Task[None] | None = None,
        copy: CopyRead | None = None,
    ) -> None:
        if session_id in self._tailers:
            return
        source = self._byte_source(
            runtime, session_id, thread_id, cwd, config_dir, launch_target
        )
        earlier = []
        for hop in copy.earlier if copy is not None else ():
            hop_source = self._byte_source(
                runtime, session_id, hop.thread, cwd, config_dir, launch_target
            )
            earlier.append((hop_source, _boundary_lookup(hop_source, hop.boundary)))
        session = runtime.storage.get_session(session_id)
        backend_id = session.backend if session is not None else self.id
        tailer = TranscriptTailer(
            session_id=session_id,
            source=source,
            runtime=runtime,
            plugin=self,
            # A copy's own records are not in the event DB yet, so it is read from
            # its start.
            start_at_end=start_at_end and copy is None,
            context_window_resolver=self._context_window_resolver_for(
                runtime, backend_id
            ),
            copy_boundary=(
                _boundary_lookup(source, copy.boundary) if copy is not None else None
            ),
            replay_hops=earlier,
            quiet_history=copy.quiet_history if copy is not None else False,
        )
        run = tailer.run() if after is None else _run_tailer_after(after, tailer)
        self._tailers[session_id] = _TailerRun(tailer, asyncio.create_task(run))

    async def _cancel_tailer(self, session_id: str) -> None:
        # The pane goes with its tailer, and what was typed into it goes too.
        self.unsubmitted.pop(session_id, None)
        if (run := self._tailers.pop(session_id, None)) is not None:
            if run.tailer.catching_up:
                # Started on a copy and not through it yet: stopping lets it emit
                # the copy's records, which cancelling would lose.
                run.tailer.stop()
                await asyncio.wait({run.task}, timeout=_CANCEL_GRACE_SECONDS)
            with suppress(Exception):
                await cancel_and_wait(run.task)

    def _byte_source(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        thread_id: str,
        cwd: str,
        config_dir: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> ClaudeTranscriptSource:
        # A local session tails the shared projects tree directly; a session on
        # an SSH launch target reads its transcript over the remote filesystem
        # seam. The selection lives here in the transport plugin so the runtime
        # stays unaware of Claude-specific transcript storage.
        if launch_target is None:
            return LocalTranscriptByteSource(cwd, thread_id, config_dir)
        return RemoteClaudeTranscriptByteSource(
            runtime, session_id, thread_id, launch_target, config_dir
        )

    async def follow_clear(self, runtime: "SessionRuntime", session_id: str) -> bool:
        """Move the session's thread id and tailer onto the transcript a
        ``/clear`` just started. Returns whether it was found."""
        session = runtime.storage.get_session(session_id)
        if session is None:
            return False
        parent = session.transport_state.get("thread_id")
        if not isinstance(parent, str) or not parent:
            return False
        launch_target = runtime._find_launch_target(session.launch_target_id)
        config_dir = self._config_dir(session)
        source = self._byte_source(
            runtime, session_id, parent, session.cwd, config_dir, launch_target
        )
        try:
            async with asyncio.timeout(_CLEAR_LOOKUP_DEADLINE_SECONDS):
                while (
                    successor := await asyncio.to_thread(
                        source.find_clear_successor,
                        parent,
                        _CLEAR_SUCCESSOR_MAX_AGE_SECONDS,
                    )
                ) is None:
                    await asyncio.sleep(_CLEAR_LOOKUP_INTERVAL_SECONDS)
        except TimeoutError:
            return False
        return await self._swap_thread(
            runtime,
            session,
            tip=successor,
            closed="Question closed: /clear started a new conversation",
        )

    async def _swap_thread(
        self,
        runtime: "SessionRuntime",
        seen: SessionRecord,
        *,
        tip: str,
        closed: str,
        copy: CopyRead | None = None,
    ) -> bool:
        """Move the session's tailer and thread id to ``tip``, reading ``copy`` when
        given. False when the session no longer runs on the thread and pane ``seen``
        shows."""
        # Check and swap without yielding to the loop, so no relaunch or
        # terminate interleaves: one in flight has popped the tailer, and one
        # that finished has replaced the pane, even when it resumed this thread.
        session = runtime.storage.get_session(seen.id)
        old = self._tailers.get(seen.id)
        if (
            session is None
            or old is None
            or old.task.done()
            or any(
                session.transport_state.get(key) != seen.transport_state.get(key)
                for key in ("thread_id", "tmux_pane")
            )
        ):
            return False
        old.tailer.stop()
        del self._tailers[seen.id]
        self._start_tailer(
            runtime,
            seen.id,
            tip,
            session.cwd,
            config_dir=self._config_dir(session),
            launch_target=runtime._find_launch_target(session.launch_target_id),
            # Starts after the old tailer's final drain, so events stay in
            # transcript order.
            after=old.task,
            copy=copy,
        )
        fields: dict[str, Any] = {
            "transport_state": {**session.transport_state, "thread_id": tip}
        }
        if copy is None:
            # A copy carries the conversation, and so its context.
            fields["context_usage"] = None
            fields["transport_state"][CONVERSATION_FROM_KEY] = (
                runtime.storage.next_sequence(seen.id)
            )
        await runtime.update_session_fields(seen.id, **fields)
        await runtime.questions.close_open(seen.id, closed)
        if copy is not None:
            await _note_copy(runtime, seen.id, tip)
        log.info(
            "following onto a new thread",
            extra={"session_id": seen.id, "thread_id": tip},
        )
        return True

    async def _process_hops(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        source: LiveCopySource,
        watch: CopyWatch,
    ) -> list[Hop]:
        state = session.transport_state
        parent, pid = state.get("thread_id"), state.get("pid")
        if not isinstance(parent, str) or not isinstance(pid, int):
            return []
        return await process_hops(
            source,
            parent,
            pid,
            state.get("tmux_pane"),
            watch,
            OwnedThreads(runtime.storage.list_sessions, session.id),
        )

    async def follow_process_thread(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        source: LiveCopySource,
        watch: CopyWatch,
    ) -> bool:
        """Move the session onto the copy its claude process's registry entry names,
        when the lineage shows it to be a copy of the session's thread. True when it
        moved, in which case the tailer that asked has been stopped."""
        copy = CopyRead.through(
            await self._process_hops(runtime, session, source, watch)
        )
        return copy is not None and await self._swap_thread(
            runtime,
            session,
            tip=copy.thread,
            copy=copy,
            closed="Question closed: the session moved to a copy of its conversation",
        )

    async def _restore_copy(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        *,
        live_pane: bool,
        quiet_history: bool,
    ) -> CopyRead | None:
        """The copy the session's conversation has continued in, or ``None`` to
        stay on its own thread.

        A pane that may be alive (``live_pane``) on the host its process runs on is
        asked which thread the process writes; otherwise the copies' own lineage
        decides, and the most recently written thread wins. ``quiet_history`` is for
        a relaunch, whose new process sets the status itself."""
        parent = session.transport_state.get("thread_id")
        if not isinstance(parent, str) or not parent:
            return None
        source = self._byte_source(
            runtime,
            session.id,
            parent,
            session.cwd,
            self._config_dir(session),
            runtime._find_launch_target(session.launch_target_id),
        )
        try:
            if live_pane and isinstance(source, LiveCopySource):
                hops = await self._process_hops(runtime, session, source, CopyWatch())
            else:
                hops = await newest_copy_hops(
                    source,
                    parent,
                    OwnedThreads(runtime.storage.list_sessions, session.id),
                )
        except Exception:
            log.warning(
                "copy lookup failed",
                extra={"session_id": session.id, "thread_id": parent},
                exc_info=True,
            )
            return None
        return CopyRead.through(hops, quiet_history=quiet_history)

    async def _resumable_thread(
        self,
        session: SessionRecord,
        launch_target: SshLaunchTargetConfig | None,
        parent: str | None,
        copy: CopyRead | None,
    ) -> tuple[str | None, CopyRead | None]:
        """The first of the copy and its parent that the CLI can resume, and the
        copy when that is it."""
        for thread in [*([copy.thread] if copy is not None else []), parent]:
            if thread and await self._conversation_exists(
                thread, session.cwd, launch_target, self._config_dir(session)
            ):
                return thread, copy if copy and thread == copy.thread else None
        return None, None

    async def settle_transcript(self, session_id: str) -> None:
        if run := self._tailers.get(session_id):
            # A caller gives up by cancelling, which ``wait`` does not pass on to
            # the tailer's task.
            await asyncio.wait(
                [run.tailer.next_read(), run.task], return_when=asyncio.FIRST_COMPLETED
            )

    def expected_interrupt(self, session_id: str) -> ExpectedInterrupt | None:
        run = self._tailers.get(session_id)
        return run.tailer.expected_interrupt if run else None

    def model_dialogs(self, session_id: str) -> model_dialog.ModelDialogWatcher | None:
        run = self._tailers.get(session_id)
        return run.tailer.dialogs.models if run else None

    async def close_model_dialogs(
        self, runtime: "SessionRuntime", session_id: str, note: str
    ) -> None:
        # First, so that a poll while the card closes raises no other.
        if (models := self.model_dialogs(session_id)) is not None:
            models.dismiss()
        await model_dialog.close_cards(runtime, session_id, note)

    async def reply_refusal(
        self, session_id: str, pending: PendingTtyApproval
    ) -> str | None:
        """Why a reply to ``pending`` must not be sent, or None when it may be."""
        if (run := self._tailers.get(session_id)) is None:
            return UNCONFIRMED_REPLY_NOTE
        return await run.tailer.dialogs.reply_refusal(pending)

    def mark_replied(self, session_id: str, pending: PendingTtyApproval) -> None:
        """Note that ``pending``'s key was pressed."""
        if run := self._tailers.get(session_id):
            run.tailer.dialogs.mark_answered(pending)

    async def refuse_reply(
        self, runtime: "SessionRuntime", session_id: str, note: str
    ) -> None:
        """Close the card of a reply that was not sent, with ``note`` on why."""
        # Forgotten before the entry goes, so the next poll raises what is on
        # screen as a new request.
        if run := self._tailers.get(session_id):
            run.tailer.dialogs.forget()
        await self.drop_pending_approval(runtime, session_id, note)

    async def drop_pending_approval(
        self, runtime: "SessionRuntime", session_id: str, note: str
    ) -> PendingTtyApproval | None:
        """Forget the session's pending approval and post the note that closes
        its card."""
        pending = self._pending_approvals.pop(session_id, None)
        if pending is not None:
            await runtime._record_system_event(
                session_id,
                note,
                metadata={
                    "method": "approval.invalidated",
                    "approval_id": pending.approval_id,
                },
            )
        return pending

    async def terminate_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        await self._tmux.terminate_session(runtime, session)
        await self.drop_pending_approval(
            runtime, session.id, "Pending approval cleared by terminate"
        )
        await self.close_model_dialogs(
            runtime, session.id, "Question closed: the session was terminated"
        )
        await self._cancel_tailer(session.id)
        await self._remove_session_hooks(runtime, session)

    async def create_session(
        self,
        runtime: "SessionRuntime",
        request: SessionCreateRequest,
        *,
        session_id: str,
        launch_target: SshLaunchTargetConfig | None,
        title: str,
        raw_log: Path,
        structured_log: Path,
        git_meta: GitMeta,
        permission_mode: str | None,
        resolved_model: str | None,
        resolved_effort: str | None,
    ) -> SessionRecord:
        _validate_custom_args(request.args)
        thread_id = str(uuid.uuid4())
        launch_args = [
            "--session-id",
            thread_id,
            *self._claude.launch_flags(
                model=resolved_model,
                effort=resolved_effort,
                permission_mode=permission_mode,
            ),
            *request.args,
        ]
        launch = await self._pane_command(
            runtime,
            session_id,
            launch_args,
            launch_target,
            request.cwd,
            request.launch_env,
        )
        try:
            target = await runtime.tmux.start_managed_session(
                session_id, request.cwd, launch.command
            )
            await runtime.tmux.pipe_output(target.pane, raw_log)
        except TmuxError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        with suppress(TmuxError):
            await runtime.tmux.resize_window(target.session, 120, 50)

        now = datetime.now(UTC)
        session = SessionRecord(
            id=session_id,
            # The driving plugin is resolved from the (agent, transport) pair,
            # so this row records the requested agent (claude_code or the
            # legacy claude_tty) while transport pins the tty-tail driver.
            backend=request.backend,
            source=SessionSource.MANAGED,
            transport=self.transport_id,
            title=title,
            cwd=request.cwd,
            launch_target_id=launch_target.id if launch_target else None,
            launch_mode=request.launch_mode,
            repo_name=git_meta.repo_name,
            branch=git_meta.branch,
            status=SessionStatus.STARTING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(raw_log),
            structured_log_path=str(structured_log),
            transport_state={
                "tmux_session": target.session,
                "tmux_window": target.window,
                "tmux_pane": target.pane,
                "pid": target.pane_pid,
                "thread_id": thread_id,
                "launch_args": launch_args,
                **launch.state(),
            },
            spawner_session_id=request.spawner_session_id,
            permission_mode=permission_mode,
            model=resolved_model,
            effort=resolved_effort,
            args=request.args,
            launch_env=request.launch_env,
        )
        runtime.storage.create_session(session)
        await runtime._record_system_event(
            session.id,
            f"Claude TUI session started (thread {thread_id})",
            status=SessionStatus.IDLE,
        )
        self._start_tailer(
            runtime,
            session.id,
            thread_id,
            request.cwd,
            config_dir=self._config_dir_from_env(request.launch_env),
            launch_target=launch_target,
        )
        self._spawn_rate_limit_watcher(runtime, session)
        return runtime.get_session(session.id)

    async def restore_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        # The caller's snapshot can predate the teardown that stopped a tailer
        # which moved the session's folder.
        session = runtime.get_session(session.id)
        state = session.transport_state
        thread_id: str | None = state.get("thread_id")

        if session.status != SessionStatus.EXITED:
            if model_picker.STATE_KEY in state:
                transport = self._pane_transport(runtime, session)
                await transport.close_interrupted_pick(session.id)
            # Boot-time restore: pane should still be running.  Start the
            # tailer at the current end of the transcript so we don't replay
            # records that are already in the event DB, unless the process has
            # moved onto a copy whose own records are not.
            copy = await self._restore_copy(
                runtime, session, live_pane=True, quiet_history=False
            )
            if copy is not None:
                thread_id = copy.thread
                # The lookup yielded; another writer may have changed the state.
                state = runtime.get_session(session.id).transport_state
                await runtime.update_session_fields(
                    session.id, transport_state={**state, "thread_id": thread_id}
                )
                await _note_copy(runtime, session.id, thread_id)
            if thread_id:
                self._start_tailer(
                    runtime,
                    session.id,
                    thread_id,
                    session.cwd,
                    start_at_end=True,
                    config_dir=self._config_dir(session),
                    launch_target=runtime._find_launch_target(session.launch_target_id),
                    copy=copy,
                )
            else:
                log.warning(
                    "restored session has no thread_id; "
                    "transcript tailer not started",
                    extra={"session_id": session.id},
                )
            self._spawn_rate_limit_watcher(runtime, session)
            return

        # EXITED reconnect: relaunch a new tmux session.
        old_tmux_session = state.get("tmux_session")
        if old_tmux_session:
            with suppress(TmuxError):
                await runtime.tmux.kill_session(old_tmux_session)
        self.unsubmitted.pop(session.id, None)

        launch_target = runtime._find_launch_target(session.launch_target_id)
        session = await leave_removed_folder(runtime, session)
        state = session.transport_state
        stored_args = state.get("launch_args")
        # After a transport switch the state is reset to the neutral native-thread
        # handoff (no launch_args); fall back to the persisted custom args so they
        # survive the switch.
        base_args = _scrub_session_args(
            stored_args if isinstance(stored_args, list) else list(session.args)
        )
        await self.close_model_dialogs(
            runtime, session.id, "Question closed: the session restarted"
        )
        # `--resume` restores only a model the CLI recognizes in the transcript
        # (a custom gateway model falls back to the default), so pin the controls.
        control_flags = self._claude.launch_flags(
            model=_relaunch_model(session.model, stored_args),
            effort=session.effort,
            permission_mode=session.permission_mode,
        )

        effective_thread_id, copy = await self._resumable_thread(
            session,
            launch_target,
            thread_id,
            await self._restore_copy(
                runtime, session, live_pane=False, quiet_history=True
            ),
        )

        if effective_thread_id:
            new_thread_id = effective_thread_id
            launch_args = ["--resume", effective_thread_id, *control_flags, *base_args]
        else:
            new_thread_id = str(uuid.uuid4())
            launch_args = ["--session-id", new_thread_id, *control_flags, *base_args]

        try:
            launch = await self._pane_command(
                runtime,
                session.id,
                launch_args,
                launch_target,
                session.cwd,
                session.launch_env,
            )
        except HTTPException as exc:
            await runtime._record_system_event(
                session.id,
                f"Failed to rebuild launch command for reconnect: {exc.detail}",
                status=SessionStatus.EXITED,
            )
            return

        raw_log = Path(session.raw_log_path)
        with suppress(OSError):
            raw_log.parent.mkdir(parents=True, exist_ok=True)
            raw_log.write_bytes(b"")

        try:
            target = await runtime.tmux.start_managed_session(
                session.id, session.cwd, launch.command
            )
            await runtime.tmux.pipe_output(target.pane, raw_log)
        except TmuxError as exc:
            await runtime._record_system_event(
                session.id,
                f"Failed to relaunch tmux session: {exc}",
                status=SessionStatus.EXITED,
            )
            return
        with suppress(TmuxError):
            await runtime.tmux.resize_window(target.session, 120, 50)

        new_state: dict[str, Any] = {
            "tmux_session": target.session,
            "tmux_window": target.window,
            "tmux_pane": target.pane,
            "pid": target.pane_pid,
            "thread_id": new_thread_id,
            "launch_args": launch_args,
            **launch.state(),
            **_carried_state(session.permission_mode, state),
        }
        # The respawned pane hasn't confirmed a model yet, and runs the chosen one.
        runtime.storage.update_session(
            session.id,
            transport_state=new_state,
            status=SessionStatus.STARTING,
            resolved_model=None,
            fallback_model=None,
        )
        message = (
            f"Session reconnected (resumed thread {new_thread_id})"
            if effective_thread_id
            else "Session reconnected (new thread)"
        )
        await runtime._record_system_event(
            session.id, message, status=SessionStatus.IDLE
        )
        if copy is not None:
            await _note_copy(runtime, session.id, new_thread_id)
        # Resuming an existing thread reopens its already-populated transcript,
        # whose records are already in the event DB; tail from the end so they
        # are not replayed, unless it is a copy, whose own records are not. A new
        # thread starts an empty file, so read from 0.
        self._start_tailer(
            runtime,
            session.id,
            new_thread_id,
            session.cwd,
            start_at_end=effective_thread_id is not None,
            config_dir=self._config_dir(session),
            launch_target=launch_target,
            copy=copy,
        )
        self._spawn_rate_limit_watcher(runtime, session)

    async def fork_session(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        new_session_id: str,
        title: str,
        raw_log: Path,
        structured_log: Path,
        plan: ForkPlan | None = None,
    ) -> SessionRecord:
        src_thread_id: str | None = session.transport_state.get("thread_id")
        if not src_thread_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="claude_tty session has no thread id to fork from",
            )
        launch_target = (
            runtime._find_launch_target(session.launch_target_id)
            if session.launch_target_id
            else None
        )
        stored_args = session.transport_state.get("launch_args")
        base_args = _scrub_session_args(
            stored_args if isinstance(stored_args, list) else []
        )
        control_flags = self._claude.launch_flags(
            model=_relaunch_model(session.model, stored_args),
            effort=session.effort,
            permission_mode=session.permission_mode,
        )
        config_dir = self._config_dir(session)
        new_thread_id = str(uuid.uuid4())
        folder = await relaunch_folder(runtime, session)
        # Before the transcript copy, which a refused launch would orphan.
        runtime._require_pane_folder(launch_target, folder)
        # Before the pane starts, which a failed git lookup would leave behind.
        fields = await folder_fields(session, folder)
        # Claude writes a --fork-session transcript only after the first turn.
        # Copying it under the new thread id lets the resumed pane reopen the
        # full history now, and clone_transcript seeds the event DB so the fork
        # renders on creation; the pane re-reads the copied file, so the tailer
        # starts at its end. Without a parent transcript to copy, fall back to
        # the native lazy fork.
        # The transcript copy this fork made, which its failure removes.
        copy: forking.TranscriptFile | None
        if plan is not None and plan.cut is not None:
            # A cut has no other way to be made, so a failure ends the fork.
            copy = await forking.write_cut(
                runtime, session, self, config_dir, new_thread_id, plan.cut
            )
        else:
            copy = await self._materialize_forked_transcript(
                session, src_thread_id, new_thread_id, config_dir, launch_target
            )
        materialized = copy is not None
        if plan is not None and not materialized:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="cannot copy the conversation's transcript",
            )
        if materialized:
            launch_args = ["--resume", new_thread_id, *control_flags, *base_args]
        else:
            launch_args = [
                "--resume",
                src_thread_id,
                "--fork-session",
                "--session-id",
                new_thread_id,
                *control_flags,
                *base_args,
            ]
        try:
            launch = await self._pane_command(
                runtime,
                new_session_id,
                launch_args,
                launch_target,
                folder,
                session.launch_env,
            )
            raw_log.parent.mkdir(parents=True, exist_ok=True)
            raw_log.touch(exist_ok=True)
            try:
                target = await runtime.tmux.start_managed_session(
                    new_session_id, folder, launch.command
                )
                await runtime.tmux.pipe_output(target.pane, raw_log)
            except TmuxError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
            with suppress(TmuxError):
                await runtime.tmux.resize_window(target.session, 120, 50)

            now = datetime.now(UTC)
            new_session = SessionRecord(
                id=new_session_id,
                # Inherit the source session's agent so a forked
                # claude_code+claude_tty session stays backend=claude_code,
                # transport=claude_tty.
                backend=session.backend,
                source=SessionSource.MANAGED,
                transport=self.transport_id,
                title=title,
                **fields,
                launch_target_id=session.launch_target_id,
                status=SessionStatus.STARTING,
                created_at=now,
                updated_at=now,
                last_event_at=now,
                raw_log_path=str(raw_log),
                structured_log_path=str(structured_log),
                transport_state={
                    "tmux_session": target.session,
                    "tmux_window": target.window,
                    "tmux_pane": target.pane,
                    "pid": target.pane_pid,
                    "thread_id": new_thread_id,
                    "launch_args": launch_args,
                    **launch.state(),
                    **_carried_state(session.permission_mode, session.transport_state),
                    **carried_state(session.transport_state),
                },
                permission_mode=session.permission_mode,
                model=session.model,
                effort=session.effort,
                args=session.args,
                launch_env=session.launch_env,
                account_profile_id=session.account_profile_id,
                account_profile_label=session.account_profile_label,
            )
            runtime.storage.create_session(new_session)
            if materialized:
                await runtime.clone_transcript(session.id, new_session_id, plan)
            await note_removed_folder(runtime, new_session_id, session, folder)
            await runtime.record_fork_note(
                new_session_id,
                session,
                f"Claude TUI forked from {session.title or session.id} "
                f"(thread {new_thread_id})",
                plan,
            )
            self._start_tailer(
                runtime,
                new_session_id,
                new_thread_id,
                folder,
                start_at_end=materialized,
                config_dir=self._config_dir(new_session),
                launch_target=launch_target,
            )
            self._spawn_rate_limit_watcher(runtime, new_session)
        except BaseException:
            await self._discard_fork(runtime, new_session_id, copy, launch_target)
            raise
        return runtime.get_session(new_session_id)

    async def _discard_fork(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        copy: forking.TranscriptFile | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> None:
        """Remove the pane, tailer, approval hook and transcript copy of a fork
        that failed."""
        await self._cancel_tailer(session_id)
        with suppress(TmuxError):
            await runtime.tmux.kill_session(session_id)
        await self._remove_hooks(runtime, session_id, launch_target)
        if copy is not None:
            try:
                await asyncio.to_thread(copy.remove)
            except (OSError, TranscriptUnavailableError):
                log.warning(
                    "cannot remove the transcript copy of a failed fork",
                    extra={"session_id": session_id},
                )

    async def fork_options(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> ForkOptions:
        return await forking.fork_options(
            runtime, session, self, self._config_dir(session)
        )

    async def plan_fork(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        start: ForkFromCompaction | ForkFromMessage | None,
        end: ForkEnd | None,
    ) -> ForkPlan:
        return await forking.plan_fork(
            runtime, session, start, end, self, self._config_dir(session)
        )

    async def compaction_summary(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> str | None:
        return await forking.compaction_summary(
            runtime, session, self, self._config_dir(session)
        )

    async def _materialize_forked_transcript(
        self,
        session: SessionRecord,
        src_thread_id: str,
        new_thread_id: str,
        config_dir: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> forking.TranscriptFile | None:
        """Copy the parent transcript under ``new_thread_id`` and return the
        copy. Any failure returns ``None`` for the caller's native-fork
        fallback; runs off the event loop since filesystem and SSH ops block.
        """
        try:
            return await asyncio.to_thread(
                self._copy_transcript,
                session,
                src_thread_id,
                new_thread_id,
                config_dir,
                launch_target,
            )
        except Exception:  # noqa: BLE001
            log.warning(
                "failed to materialize forked transcript; falling back to native fork",
                extra={"session_id": session.id, "thread_id": src_thread_id},
            )
            return None

    def _copy_transcript(
        self,
        session: SessionRecord,
        src_thread_id: str,
        new_thread_id: str,
        config_dir: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> forking.TranscriptFile | None:
        if launch_target is None:
            src = find_local_transcript(session.cwd, src_thread_id, config_dir)
            if src is None:
                return None
            # ``--resume`` finds the copy by id from any folder.
            dst = src.parent / f"{new_thread_id}.jsonl"
            shutil.copy2(src, dst)
            return forking.TranscriptFile(str(dst), None)
        fs = RemoteTranscriptFilesystem(launch_target)
        config_root = resolve_remote_config_root(config_dir, launch_folder(session), fs)
        matches = fs.glob_artifacts(session, self, config_root)
        if len(matches) != 1:
            return None
        dst_remote = posixpath.join(
            posixpath.dirname(matches[0]), f"{new_thread_id}.jsonl"
        )
        fs.copy_file(matches[0], dst_remote, 0o600)
        return forking.TranscriptFile(dst_remote, launch_target)

    # ── Control swaps (restart-with-resume) ──────────────────────────────────

    async def apply_model(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        model: str | None,
    ) -> None:
        await self._restart_with_args(runtime, session, model=model)

    async def apply_permission_mode(
        self, runtime: "SessionRuntime", session: SessionRecord, mode: str
    ) -> None:
        await self._restart_with_args(runtime, session, permission_mode=mode)

    async def apply_effort(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        effort: str | None,
    ) -> bool:
        return await self._restart_with_args(runtime, session, effort=effort)

    def effort_swap_message(self, effort: str | None) -> str:
        return self._claude.effort_swap_message(effort)

    async def _restart_with_args(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        *,
        model: Any = _UNSET,
        effort: Any = _UNSET,
        permission_mode: Any = _UNSET,
    ) -> bool:
        """Relaunch the pane with ``--resume <thread>`` and a rebuilt flag set.

        Each setting the caller leaves out keeps the session's current value.
        Returns ``True`` when a restart happened, ``False`` when the requested
        value was already active.
        """
        field = (
            "model"
            if model is not _UNSET
            else "effort" if effort is not _UNSET else "permission mode"
        )
        # The swap kills the pane and respawns ``--resume``, which interrupts
        # any in-flight turn — acceptable (the frontend warns first) and the
        # only way to apply the change. A STARTING pane has nothing to resume
        # yet, so reject that one state.
        if session.status is SessionStatus.STARTING:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"cannot change {field} while the session is starting",
            )
        interrupting = session.status in {
            SessionStatus.RUNNING,
            SessionStatus.WAITING_INPUT,
        }

        new_model = session.model if model is _UNSET else model
        new_effort = session.effort if effort is _UNSET else effort
        new_permission_mode = (
            session.permission_mode if permission_mode is _UNSET else permission_mode
        )
        current = (
            session.model or None,
            session.effort or None,
            session.permission_mode or None,
        )
        merged = (new_model or None, new_effort or None, new_permission_mode or None)
        # Picking the chosen model while Claude runs another switches back.
        switching_back = model is not _UNSET and session.fallback_model is not None
        if merged == current and not switching_back:
            return False

        state = session.transport_state
        thread_id = state.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="claude_tty session has no thread id to resume",
            )

        launch_target = runtime._find_launch_target(session.launch_target_id)
        if launch_target is None:
            # Past the kill, a launch refused for a missing folder strands the
            # session.
            runtime._require_pane_folder(None, await relaunch_folder(runtime, session))
        # The registry entry goes with the process, so ask it before the kill.
        copy = await self._restore_copy(
            runtime, session, live_pane=True, quiet_history=True
        )
        old_tmux_session = state.get("tmux_session")
        if old_tmux_session:
            with suppress(TmuxError):
                await runtime.tmux.kill_session(old_tmux_session)
        await self.drop_pending_approval(
            runtime, session.id, "Pending approval cleared by restart"
        )
        await self.close_model_dialogs(
            runtime, session.id, "Question closed: the session restarted"
        )
        await self._cancel_tailer(session.id)
        # The tailer may have moved the session's folder up to here.
        session = runtime.get_session(session.id)
        session = await leave_removed_folder(runtime, session)
        state = session.transport_state
        # A live follow may have moved the session while the pane was killed; the
        # copy looked up above was for the thread it moved off.
        fresh = state.get("thread_id")
        if isinstance(fresh, str) and fresh != thread_id:
            thread_id, copy = fresh, None
        resumed_thread, copy = await self._resumable_thread(
            session, launch_target, thread_id, copy
        )
        resumed = resumed_thread is not None
        thread_id = resumed_thread or thread_id

        stored_args = state.get("launch_args")
        base_args = _scrub_session_args(
            stored_args if isinstance(stored_args, list) else []
        )
        flag_pairs = self._claude.launch_flags(
            # With no model requested, the record's, read again: a switch may
            # have recorded one meanwhile.
            model=_relaunch_model(
                merged[0] if model is not _UNSET else session.model,
                stored_args,
                picked_default=model is None,
            ),
            effort=merged[1],
            permission_mode=merged[2],
        )

        # The thread file is only written on first input, so a settings change
        # made before the session's first turn has nothing to resume — relaunching
        # with `--resume` makes the CLI exit with "no conversation found" and kills
        # the pane. Reuse the same thread id via `--session-id` in that case so the
        # relaunch starts the (still-empty) conversation cleanly with the new flags.
        identity = ["--resume", thread_id] if resumed else ["--session-id", thread_id]
        launch_args = [*identity, *flag_pairs, *base_args]
        launch = await self._pane_command(
            runtime,
            session.id,
            launch_args,
            launch_target,
            session.cwd,
            session.launch_env,
        )
        raw_log = Path(session.raw_log_path)
        with suppress(OSError):
            raw_log.parent.mkdir(parents=True, exist_ok=True)
            raw_log.write_bytes(b"")
        try:
            target = await runtime.tmux.start_managed_session(
                session.id, session.cwd, launch.command
            )
            await runtime.tmux.pipe_output(target.pane, raw_log)
        except TmuxError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        with suppress(TmuxError):
            await runtime.tmux.resize_window(target.session, 120, 50)

        new_state: dict[str, Any] = {
            "tmux_session": target.session,
            "tmux_window": target.window,
            "tmux_pane": target.pane,
            "pid": target.pane_pid,
            "thread_id": thread_id,
            "launch_args": launch_args,
            **launch.state(),
        }
        # Entering plan, the mode held until now is the one to restore.
        if new_permission_mode == "plan" and session.permission_mode != "plan":
            state = {**state, "pre_plan_mode": session.permission_mode}
        new_state.update(_carried_state(new_permission_mode, state))
        # The respawn may run a different model; the no-op early return above
        # keeps a benign relaunch from reaching here.
        runtime.storage.update_session(
            session.id,
            transport_state=new_state,
            status=SessionStatus.STARTING,
            resolved_model=None,
            fallback_model=None,
        )
        note = (
            f"Interrupted the running turn and restarted Claude TUI session to "
            f"apply {field} change (thread {thread_id})"
            if interrupting
            else f"Restarted Claude TUI session to apply {field} change (thread {thread_id})"
        )
        await runtime._record_system_event(
            session.id,
            note,
            status=SessionStatus.IDLE,
        )
        if copy is not None:
            await _note_copy(runtime, session.id, thread_id)
        # A resumed thread reopens its already-populated transcript (records are
        # in the event DB) so tail from the end, unless it is a copy, whose own
        # records are not; a fresh --session-id thread starts an empty file, so
        # read from byte 0.
        self._start_tailer(
            runtime,
            session.id,
            thread_id,
            session.cwd,
            start_at_end=resumed,
            config_dir=self._config_dir(session),
            launch_target=launch_target,
            copy=copy,
        )
        return True

    # ── AskUserQuestion ──────────────────────────────────────────────────────

    async def cleanup_side_questions_on_delete(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        # No stale-snapshot guard: the helper re-reads fresh state under the
        # per-session lock (and returns cheaply when there is nothing to clean),
        # so a /btw persisted after this snapshot is still cleaned up.
        await _sq.delete_session_side_questions(runtime, self._claude, session)

    async def fork_side_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        side_question_id: str,
        *,
        new_session_id: str,
        title: str,
        raw_log: Path,
        structured_log: Path,
    ) -> SessionRecord:
        async def _bring_up(new_session: SessionRecord, fork_thread_id: str) -> None:
            await self._launch_resumed_pane(
                runtime, session, new_session, fork_thread_id
            )

        return await _sq.fork_aside(
            runtime,
            session,
            side_question_id,
            new_session_id=new_session_id,
            transport_id=self.transport_id,
            title=title,
            raw_log=raw_log,
            structured_log=structured_log,
            bring_up=_bring_up,
        )

    async def _launch_resumed_pane(
        self,
        runtime: "SessionRuntime",
        parent: SessionRecord,
        new_session: SessionRecord,
        thread_id: str,
    ) -> None:
        """Bring up a managed tmux pane resuming ``thread_id`` for a forked aside.

        The aside already forked a self-contained thread off the parent, so we
        resume it directly (no second ``--fork-session``); the new session owns
        it. Custom args come from ``parent``; the controls are pinned from
        ``new_session``, which copied them from ``parent``, mirroring
        :meth:`fork_session` minus the re-fork.
        """
        launch_target = (
            runtime._find_launch_target(parent.launch_target_id)
            if parent.launch_target_id
            else None
        )
        stored_args = parent.transport_state.get("launch_args")
        base_args = _scrub_session_args(
            stored_args if isinstance(stored_args, list) else []
        )
        launch_args = [
            "--resume",
            thread_id,
            *self._claude.launch_flags(
                model=_relaunch_model(new_session.model, stored_args),
                effort=new_session.effort,
                permission_mode=new_session.permission_mode,
            ),
            *base_args,
        ]
        folder = await relaunch_folder(runtime, parent)
        launch = await self._pane_command(
            runtime,
            new_session.id,
            launch_args,
            launch_target,
            folder,
            parent.launch_env,
        )
        raw_log = Path(new_session.raw_log_path)
        raw_log.parent.mkdir(parents=True, exist_ok=True)
        raw_log.touch(exist_ok=True)
        target = await runtime.tmux.start_managed_session(
            new_session.id, folder, launch.command
        )
        # Once the pane (a live `claude --resume`) exists, any later failure must
        # kill it before re-raising — otherwise fork_aside's rollback restores the
        # source aside while an unmanaged process still holds the same fork thread.
        try:
            await runtime.tmux.pipe_output(target.pane, raw_log)
            with suppress(TmuxError):
                await runtime.tmux.resize_window(target.session, 120, 50)
            runtime.storage.update_session(
                new_session.id,
                transport_state={
                    "tmux_session": target.session,
                    "tmux_window": target.window,
                    "tmux_pane": target.pane,
                    "pid": target.pane_pid,
                    "thread_id": thread_id,
                    "launch_args": launch_args,
                    **launch.state(),
                    **_carried_state(
                        new_session.permission_mode, parent.transport_state
                    ),
                },
                status=SessionStatus.STARTING,
                **await folder_fields(parent, folder),
            )
            await note_removed_folder(runtime, new_session.id, parent, folder)
            await runtime._record_system_event(
                new_session.id,
                f"Promoted side question to a session (resumed thread {thread_id})",
                status=SessionStatus.IDLE,
            )
            # The transcript (parent + aside Q&A) is already seeded in the event
            # DB by fork_aside, so tail from the end and only pick up turns added
            # from here.
            self._start_tailer(
                runtime,
                new_session.id,
                thread_id,
                folder,
                start_at_end=True,
                config_dir=self._config_dir(new_session),
                launch_target=launch_target,
            )
            self._spawn_rate_limit_watcher(runtime, new_session)
        except Exception:
            with suppress(TmuxError):
                await runtime.tmux.kill_session(target.session)
            raise

    async def dismiss_side_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        side_question_id: str,
    ) -> None:
        await _sq.dismiss_aside(runtime, self._claude, session, side_question_id)

    async def answer_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        answer: str,
        tool_use_id: str | None,
        answers: list[dict[str, Any]] | None,
    ) -> SessionRecord:
        """Deliver an answer to an open question.

        A safeguard dialog's card presses the chosen option in the pane. An
        AskUserQuestion popup was Esc-dismissed when the tailer surfaced it, so
        its answer is an ordinary message and any such question the transcript
        still shows as open can be answered, oldest included. A synthetic
        tool_result closes the card and a styled answers card records the
        choices.
        """
        event = runtime.questions.resolve_open(session.id, tool_use_id)
        tool_use_id = event.metadata["tool_use_id"]
        if model_dialog.is_model_dialog(event):
            return await self._answer_model_dialog(
                runtime, session, event, answer, answers
            )
        with runtime.questions.operation(session.id, tool_use_id):
            transport = runtime.transport_for(session)
            await transport.send_input(
                session,
                f"User has answered your questions: {answer}. "
                "You can now continue with the user's answers in mind.",
            )

            updated = await runtime.questions.record_answer(
                session.id, tool_use_id, answer, answers
            )
        return updated

    @staticmethod
    def _pane_transport(
        runtime: "SessionRuntime", session: SessionRecord
    ) -> "ClaudeTtyTransport":
        from waypoint.backends.claude_tty.transport import ClaudeTtyTransport

        transport = runtime.transport_for(session)
        assert isinstance(transport, ClaudeTtyTransport)
        return transport

    async def _answer_model_dialog(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        event: EventRecord,
        answer: str,
        answers: list[dict[str, Any]] | None,
    ) -> SessionRecord:
        """Press the chosen option of a safeguard dialog."""
        tool_use_id = event.metadata["tool_use_id"]
        number = model_dialog.chosen_option(event, answer, answers)
        transport = self._pane_transport(runtime, session)

        async def record() -> None:
            await runtime.questions.record_answer(
                session.id, tool_use_id, answer, answers
            )

        with runtime.questions.operation(session.id, tool_use_id):
            await transport.answer_model_dialog(session, event, number, record)
        return runtime.get_session(session.id)

    def question_liveness(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        tool_use_ids: list[str],
    ) -> dict[str, QuestionLiveness]:
        # An AskUserQuestion popup was Esc-dismissed when the tailer surfaced it,
        # so its card is a Waypoint proxy that lives until resolved; it only
        # needs a live pane to deliver an answer.
        if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            return dict.fromkeys(tool_use_ids, QuestionLiveness.UNAVAILABLE)
        states = dict.fromkeys(tool_use_ids, QuestionLiveness.ACTIONABLE)
        # A safeguard dialog still waits in the pane, so its card lives only as
        # long as the dialog does.
        for tool_use_id in tool_use_ids:
            if tool_use_id.startswith(model_dialog.MODEL_DIALOG_ID_PREFIX):
                models = self.model_dialogs(session.id)
                states[tool_use_id] = (
                    models.liveness(tool_use_id)
                    if models
                    else QuestionLiveness.UNAVAILABLE
                )
        return states

    async def decline_question(
        self, runtime: "SessionRuntime", session: SessionRecord, tool_use_id: str
    ) -> QuestionDecline:
        event = runtime.questions.resolve_open(session.id, tool_use_id)
        if not model_dialog.is_model_dialog(event):
            # The agent moved on when its popup was dismissed, so nothing is sent.
            return QuestionDecline.AGENT_IDLE
        # Esc, as the dialog's footer offers; the turn ends.
        transport = self._pane_transport(runtime, session)
        await transport.answer_model_dialog(session, event, None)
        return QuestionDecline.AGENT_IDLE

    # ── Thread discovery + import ────────────────────────────────────────────

    def _thread_summary(self, info: ClaudeThreadInfo) -> ClaudeThreadSummary:
        return ClaudeThreadSummary(
            id=info.id,
            title=info.title,
            cwd=info.cwd,
            repo_name=info.repo_name,
            branch=info.branch,
            preview=info.preview,
            created_at=info.created_at,
            updated_at=info.updated_at,
        )

    def _imported_thread_ids(
        self, runtime: "SessionRuntime", backend: str | None = None
    ) -> set[str]:
        # Keyed on thread_id alone, which is sufficient only because claude_tty
        # imports the local store exclusively. If remote enumeration lands, switch
        # to a (launch_target_id, thread_id) key so a local import cannot mask the
        # same thread on a remote target (cf. claude_code's dedup). Filters on the
        # persisted agent id (``backend``) so an import under ``claude_code`` over
        # this transport dedups against the same agent's other transports.
        agent_id = backend or self.id
        imported: set[str] = set()
        for session in runtime.storage.list_sessions():
            if session.backend != agent_id:
                continue
            thread_id = session.transport_state.get("thread_id")
            if isinstance(thread_id, str) and thread_id:
                imported.add(thread_id)
        return imported

    async def list_threads(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> list[ClaudeThreadSummary]:
        # Remote enumeration is a follow-up; only the local store is read here.
        if launch_target_id is not None:
            return []
        launch_target = runtime._resolve_launch_target(launch_target_id, self.id)
        env = await runtime.discovery_env(self.id, launch_target, account_profile_id)
        config_dir = config_dir_for(self.capabilities, env)
        infos = await asyncio.to_thread(list_local_claude_threads, config_dir)
        imported = self._imported_thread_ids(runtime)
        return [self._thread_summary(info) for info in infos if info.id not in imported]

    async def delete_thread(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> bool:
        # Deletion is offered by the claude_code plugin; this tty-tail driver
        # leaves supports_thread_delete False so the API never routes here.
        return False

    async def import_thread(
        self,
        runtime: "SessionRuntime",
        request: ClaudeThreadImportRequest,
        *,
        agent: str | None = None,
    ) -> SessionRecord:
        # When the runtime resolves an agent's ``claude_tty`` transport to this
        # driver, the session is persisted under that agent (e.g.
        # ``claude_code``) rather than this plugin's own id.
        backend = agent or self.id
        if request.launch_target_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="remote import not yet supported for claude_tty",
            )
        config_dir = self._config_dir_from_env(request.launch_env)
        info = await asyncio.to_thread(
            find_local_claude_thread, request.thread_id, config_dir
        )
        if info is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="claude thread not found",
            )
        runtime._require_pane_folder(None, info.cwd)
        if request.thread_id in self._imported_thread_ids(runtime, backend):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="claude thread already imported",
            )
        cwd = str(Path(info.cwd).expanduser())
        # Durable effective model — request choice, else the configured default.
        # Pin it on the resume command so the relaunched CLI is deterministic,
        # and persist it as the authoritative context-window denominator.
        effective_model = resolve_import_model_id(
            request.model, self._config(runtime).default_model_id
        )
        launch_args = ["--resume", request.thread_id]
        if effective_model:
            launch_args += ["--model", effective_model]
        session_id = runtime._generate_session_id(self.id)
        session_dir = runtime._session_dir(session_id)
        raw_log = session_dir / "raw.log"
        structured_log = session_dir / "events.jsonl"
        raw_log.parent.mkdir(parents=True, exist_ok=True)
        raw_log.touch(exist_ok=True)
        launch = await self._pane_command(
            runtime, session_id, launch_args, None, cwd, request.launch_env
        )
        try:
            target = await runtime.tmux.start_managed_session(
                session_id, cwd, launch.command
            )
            await runtime.tmux.pipe_output(target.pane, raw_log)
        except TmuxError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        with suppress(TmuxError):
            await runtime.tmux.resize_window(target.session, 120, 50)

        # Seed the context pill from the last transcript turn so the correct
        # window shows immediately; the tailer starts at EOF and would otherwise
        # leave it empty until the first new assistant message.
        seeded_context_usage = None
        artifacts = local_claude_thread_artifacts(request.thread_id, config_dir)
        if artifacts:
            seeded_context_usage = await asyncio.to_thread(
                seed_context_usage_from_transcript,
                artifacts[0],
                effective_model,
                self._context_window_resolver_for(runtime, backend),
            )

        now = datetime.now(UTC)
        session = SessionRecord(
            id=session_id,
            backend=backend,
            source=SessionSource.MANAGED,
            transport=self.transport_id,
            title=info.title,
            cwd=cwd,
            launch_target_id=None,
            repo_name=info.repo_name,
            branch=info.branch,
            status=SessionStatus.STARTING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(raw_log),
            structured_log_path=str(structured_log),
            transport_state={
                "tmux_session": target.session,
                "tmux_window": target.window,
                "tmux_pane": target.pane,
                "pid": target.pane_pid,
                "thread_id": request.thread_id,
                "launch_args": launch_args,
                **launch.state(),
            },
            model=effective_model,
            context_usage=seeded_context_usage,
            launch_env=request.launch_env,
        )
        runtime.storage.create_session(session)

        async def _read_thread_history() -> list[EventRecord]:
            return await read_local_claude_history(session.id, request.thread_id)

        await runtime.seed_thread_history(
            session.id,
            reader=_read_thread_history,
            enabled=request.import_history,
        )
        if request.import_history:
            # Same on-disk transcript the event seed above just replayed;
            # the resumed tailer starts at EOF (below), so this is the only
            # source of per-turn model/effort for the imported turns' ledger.
            for token_record in await read_local_claude_token_usage_history(
                request.thread_id, self._context_window_resolver_for(runtime, backend)
            ):
                await runtime.publish_token_usage_record(
                    session.id, token_record, publish=False
                )
        await runtime._record_system_event(
            session.id,
            f"Imported stored Claude thread ({cwd})",
            status=SessionStatus.IDLE,
            metadata={"imported_thread_id": request.thread_id},
        )
        # The resumed thread reopens an already-populated transcript; tail from
        # the end so records already on disk are not replayed into the DB (the
        # seed above has already replayed them, from the on-disk transcript
        # directly rather than the live tail).
        self._start_tailer(
            runtime,
            session.id,
            request.thread_id,
            cwd,
            start_at_end=True,
            config_dir=self._config_dir(session),
        )
        self._spawn_rate_limit_watcher(runtime, session)
        return runtime.get_session(session.id)


def _carried_state(
    permission_mode: str | None, source_state: dict[str, Any]
) -> dict[str, str]:
    """The ``transport_state`` entries a relaunch carries over: ``launch_cwd``,
    and ``pre_plan_mode`` while the session stays in plan mode.

    The tailer restores ``pre_plan_mode`` when a plan is approved; without it
    the session would drop to ``default`` instead of the mode it held before
    plan.
    """
    carried = carried_launch_cwd(source_state)
    pre_plan_mode = source_state.get("pre_plan_mode")
    if permission_mode == "plan" and isinstance(pre_plan_mode, str) and pre_plan_mode:
        carried["pre_plan_mode"] = pre_plan_mode
    return carried


class _PaneLaunch(NamedTuple):
    # What the pane runs.
    command: list[str]
    # The launch's hook folder; None where it has no hook.
    hook: str | None

    def state(self) -> dict[str, str]:
        """The launch's ``transport_state`` entries."""
        return {HOOK_STATE_KEY: self.hook} if self.hook else {}


class _TailerRun(NamedTuple):
    tailer: TranscriptTailer
    task: asyncio.Task[None]


async def _run_tailer_after(
    previous: asyncio.Task[None], tailer: TranscriptTailer
) -> None:
    # ``wait`` neither raises the previous task's outcome nor swallows this
    # task's own cancellation.
    await asyncio.wait({previous})
    await tailer.run()


def _relaunch_model(
    model: str | None, stored_args: Any, *, picked_default: bool = False
) -> str | None:
    """The ``--model`` a relaunch passes for the chosen ``model``.

    A resume with no ``--model`` restores the conversation's own model, so a pick
    of the default names it, and later relaunches keep naming it until a reply
    records the running model as the chosen one.
    """
    if model:
        return model
    named = isinstance(stored_args, list) and (
        ("--model", _DEFAULT_MODEL_ARG) in pairwise(stored_args)
    )
    return _DEFAULT_MODEL_ARG if picked_default or named else None


def _scrub_session_args(args: list[str]) -> list[str]:
    """Strip Waypoint-managed flags (and their values) from stored args.

    Removes the thread-identity flags (``--session-id``/``--resume``/
    ``--fork-session``) and the control flags (``--model``/``--effort``/
    ``--permission-mode``) so a restart can rebuild them from the merged
    session state. Custom user args pass through untouched.
    """
    valued = {
        "--session-id",
        "--resume",
        "--model",
        "--effort",
        "--permission-mode",
    }
    result: list[str] = []
    skip = 0
    for arg in args:
        if skip:
            skip -= 1
            continue
        if arg == "--fork-session":
            # Valueless toggle; drop it on its own.
            continue
        if arg in valued:
            skip = 1
            continue
        result.append(arg)
    return result


def _validate_custom_args(args: list[str]) -> None:
    """Reject Waypoint-managed flags supplied as custom CLI args.

    Thread identity and the model/effort/permission knobs are rebuilt by the
    plugin on every launch and restart; letting a user pin them through
    ``args`` would desync the stored session state from the live pane.
    """
    for arg in args:
        flag = arg.split("=", 1)[0]
        if flag in _RESERVED_CLI_FLAGS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{flag} is managed by Waypoint and cannot be passed "
                    "as a custom CLI arg"
                ),
            )
