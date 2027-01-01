"""Codex backend plugin.

Codex differs from Claude on two big knobs the capability descriptor
captures: ``model_source=LIVE_RPC`` (models come from the App Server's
``model/list`` notification, not a static alias table) and
``supports_set_effort_inline=True`` (effort is per-turn via
``turn_steer``, no session restart required). ``/compact`` is also
Codex-only today; it surfaces here as a registered slash command.
"""

import asyncio
import concurrent.futures
import json
import logging
import re
import shlex
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from fastapi import HTTPException, status
from openai_codex.client import CodexClient
from pydantic import BaseModel, Field

from waypoint.backends.account_profiles import resolve_account_profiles
from waypoint.backends.base import (
    CompactionSummary,
    ConfigDirReadiness,
    ContinuingThread,
    DefaultLaunchContract,
    ForkPlan,
    PendingPlanApproval,
    SlimmedNote,
    StreamMark,
    config_dir_for,
)
from waypoint.backends.capabilities import (
    BackendCapabilities,
    ModelSource,
    SlashCommandSpec,
)
from waypoint.backends.codex import forking
from waypoint.backends.codex.adapter import (
    ClientFactory,
    CodexAppServerAdapter,
    CodexItemsRefusedError,
    _apply_codex_args,
    default_client_factory,
)
from waypoint.backends.codex.continuations import (
    local_continuations,
    remote_continuations,
)
from waypoint.backends.codex.event_registry import (
    TurnDiffNote,
    slim_turn_diff_note,
    stream_mark,
    turn_diff_note,
)
from waypoint.backends.codex.forking import (
    CodexCut,
    CodexStart,
    CodexVersions,
    RolloutFormatError,
)
from waypoint.backends.codex.history import (
    subagent_report_sources,
    turns_to_events,
)
from waypoint.backends.codex.home import local_codex_home
from waypoint.backends.codex.normalize import PLAN_DECISIONS
from waypoint.backends.codex.pane import composer_ready, composer_submitted
from waypoint.backends.codex.permission_modes import (
    CODEX_PERMISSION_MODE_IDS,
    CODEX_PERMISSION_MODE_SPECS,
    CODEX_PERMISSION_PRESETS,
    CODEX_PLAN_MODE,
    codex_turn_params_for,
)
from waypoint.backends.codex.pictures import split_result_pictures
from waypoint.backends.codex.questions import build_reply
from waypoint.backends.codex.rate_limits import (
    codex_auth_present,
    probe_codex_status,
    probe_codex_usage_remote,
)
from waypoint.backends.codex.remote import build_remote_codex_client_factory
from waypoint.backends.codex.schemas import (
    CodexThreadImportRequest,
    CodexThreadSummary,
)
from waypoint.backends.codex.subagents import (
    ReportReadTimeout,
    ReportSource,
    read_report_within_deadline,
)
from waypoint.backends.codex.transport import input_http_error
from waypoint.backends.completions import static_slash_completions
from waypoint.backends.pictures import PictureSplit
from waypoint.backends.plugin_config import (
    AccountProfileConfig,
    PluginConfig,
    PluginLaunchTargetConfig,
)
from waypoint.backends.tmux.plugin import TmuxPlugin
from waypoint.backends.transcript_fs import TranscriptFilesystem
from waypoint.backends.transcript_fs_remote import transcript_lines
from waypoint.backends.transcripts import EarlierTranscript, TranscriptUnavailableError
from waypoint.fork_points import (
    BEFORE,
    CompactionCommand,
    map_events,
    noted_compaction,
    plan_turns,
    refused,
    unknown_format,
)
from waypoint.git_meta import GitMeta
from waypoint.launch_targets import SshLaunchTargetConfig, _resolve_local_binary
from waypoint.offload import run_read
from waypoint.questions import QuestionDecline, QuestionLiveness
from waypoint.refusals import RefusalError
from waypoint.schemas import (
    CommandCompletion,
    CompletionDispatch,
    EventRecord,
    ForkEnd,
    ForkFromCompaction,
    ForkFromMessage,
    ForkMessagesOption,
    ForkOptions,
    LaunchMode,
    SessionCreateRequest,
    SessionInputRequest,
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
)
from waypoint.transports.base import TransportAdapter

if TYPE_CHECKING:
    from waypoint.backends.context_usage_source import ContextUsageSource
    from waypoint.runtime import SessionRuntime

log = logging.getLogger("waypoint.backends.codex")
# Subagent reports an import reads at once.
_IMPORT_REPORT_READS = 4


def _event_thread_id(event: EventRecord) -> str | None:
    payload = event.metadata.get("payload")
    thread_id = payload.get("threadId") if isinstance(payload, dict) else None
    return thread_id if isinstance(thread_id, str) and thread_id else None


def _has_rollout(sessions_dir: Path, suffix: str) -> bool:
    return sessions_dir.is_dir() and any(
        entry.name.endswith(suffix)
        for entry in sessions_dir.glob("*/*/*/rollout-*.jsonl")
    )


_PLAN_PREFIX = "plan: "
_DEFAULT_SEED_NOTES = {"CLI OAuth", "remote OAuth"}

_UUID_PATTERN = (
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-" r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_UUID_RE = re.compile(r"^" + _UUID_PATTERN + r"$")


def _find_prefixed(notes: list[str], prefix: str) -> str | None:
    for note in notes:
        if note.startswith(prefix):
            value = note[len(prefix) :].strip()
            if value:
                return value
    return None


def _find_email(notes: list[str]) -> str | None:
    for note in notes:
        if note in _DEFAULT_SEED_NOTES:
            continue
        if note.startswith(_PLAN_PREFIX):
            continue
        if "@" in note and " " not in note:
            return note
    return None


class CodexPluginConfig(PluginConfig):
    """Codex plugin configuration block.

    Codex discovers its model catalogue at runtime via ``model/list``,
    so no static model list lives here — only the per-plugin defaults
    inherited from :class:`PluginConfig`. Adds ``config_overrides`` —
    ``key=value`` strings forwarded to ``codex --config K=V``.
    """

    config_overrides: list[str] = Field(default_factory=list)
    # Named account/config-dir profiles (mapped to CODEX_HOME). Only backends
    # that own a config-dir env var carry this field; the base config model
    # rejects it for other backends via extra="forbid".
    account_profiles: dict[str, AccountProfileConfig] = Field(default_factory=dict)


class CodexLaunchTargetConfig(PluginLaunchTargetConfig):
    """Per-target Codex configuration.

    Adds ``config_overrides`` — a list of ``key=value`` strings fed
    through to the remote ``codex --config K=V`` flag (typically used
    to pin reasoning effort or model on a specific dev box).
    """

    config_overrides: list[str] = Field(default_factory=list)
    # Target-level profiles merge field-by-field over the global set by id and
    # may introduce target-only ids (see account_profiles.resolve_account_profiles).
    account_profiles: dict[str, AccountProfileConfig] = Field(default_factory=dict)


class CodexPlugin(DefaultLaunchContract):
    id = "codex"
    transport_id = "codex_app_server"
    compact_command = "/compact"
    compact_takes_focus = False
    compaction_note = "Context compacted"
    superseded_note_name = "turn diff notes"
    self_compact_allow_rule: str | None = None
    # Driven over its native App Server adapter by default, or the generic
    # tmux pane wrapper as the managed-launch fallback.
    supported_transports = ("codex_app_server", "tmux")
    default_transport = "codex_app_server"
    label = "Codex"
    import_request_schema: type[BaseModel] | None = CodexThreadImportRequest
    config_schema: type[PluginConfig] = CodexPluginConfig
    launch_target_schema: type[PluginLaunchTargetConfig] = CodexLaunchTargetConfig
    extra_env: dict[str, str] = {}
    question_parks_turn = False
    capabilities = BackendCapabilities(
        is_structured=True,
        supports_resume=False,
        supports_reattach_after_exit=True,
        supports_set_model_inline=True,
        supports_set_effort_inline=True,
        supports_set_permission_mode_inline=True,
        supports_thread_discovery=True,
        supports_thread_import=True,
        supports_thread_delete=True,
        supports_fork=True,
        supports_plan_approval=True,
        supports_slash_compact=True,
        supports_approval_note=False,
        supports_attachments=True,
        supports_shell_commands=True,
        supports_custom_cli_args=True,
        supports_config_overrides=True,
        # The interactive CLI has no effort flag (see launch_flags).
        supports_terminal_launch_effort=False,
        # Codex honours "approve for session" on tool approvals
        # (adapter._map_decision) but has no persistent "always" decision.
        approval_decisions=("approve", "acceptForSession", "decline"),
        permission_modes=CODEX_PERMISSION_MODE_SPECS,
        effort_levels=(),  # discovered per-model from `model/list`
        model_source=ModelSource.LIVE_RPC,
        slash_commands=(
            SlashCommandSpec(name="status", description="Show session status"),
            SlashCommandSpec(name="compact", description="Compact the current thread"),
            SlashCommandSpec(
                name="plan",
                description="Switch to Codex Plan mode or plan the provided prompt",
                argument_hint="[prompt]",
            ),
        ),
        badges={"glyph": "X", "color": "#34d399"},
        cli_binary="codex",
        target_aliases=("codex",),
        config_dir_env_var="CODEX_HOME",
        native_thread_store="sessions",
        supports_launch_settings_with_restart=True,
    )

    def __init__(self) -> None:
        self.adapter: CodexAppServerAdapter | None = None
        self._versions = CodexVersions()

    def transport_view(self, runtime: "SessionRuntime") -> TransportAdapter:
        # Lazy to avoid the same import-cycle pattern documented in
        # `backends/claude_code/plugin.py`.
        from waypoint.backends.codex.transport import CodexTransport

        return CodexTransport(runtime, self)

    def pane_ready_for_input(self, pane_text: str) -> bool:
        return composer_ready(pane_text)

    def pane_shows_blocking_dialog(self, pane_text: str) -> bool:
        # Codex's approvals run inline in its own TUI and are not surfaced to
        # Waypoint over the generic tmux transport, and there is no pane-dialog
        # parser to read them off the screen, so the transport's dialog guard is
        # a no-op here. Add detection if a collision is ever observed.
        return False

    def confirm_pane_submit(self, pane_text: str, sent_text: str) -> bool:
        # Over the tmux/Terminal transport the Codex TUI can absorb the submit
        # Enter while ingesting a long typed line, leaving it unsent; the
        # composer no longer carrying the message is the signal it was sent.
        return composer_submitted(pane_text, sent_text)

    def setup(self, runtime: "SessionRuntime") -> None:
        # Codex's adapter wires straight to the App Server SDK with no
        # external bootstrap. The plugin owns the adapter so every call
        # site reads ``self.adapter`` instead of reaching into the
        # runtime.
        self.adapter = CodexAppServerAdapter(
            runtime._emit_adapter_event,
            runtime.session_update_callback(),
            on_token_usage=runtime.token_usage_callback(),
            task_output_capture_enabled=runtime.settings.task_output_capture_enabled,
            finish_item=runtime.item_streams.finish,
        )

    async def shutdown(self, runtime: "SessionRuntime") -> None:
        if self.adapter is not None:
            await self.adapter.shutdown()
            self.adapter = None

    def _require_adapter(self) -> CodexAppServerAdapter:
        assert self.adapter is not None, "codex plugin adapter not initialized"
        return self.adapter

    async def _register_local_rate_limit_probe(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        cwd: str,
    ) -> None:
        if self.adapter is None:
            return
        binary = (
            self._config(runtime).local_bin or self.capabilities.cli_binary or "codex"
        )

        async def _probe() -> SessionRateLimitUsage | None:
            # Probe the account the session runs as: its launch_env carries the
            # profile's CODEX_HOME, which selects the auth.json/config.toml the
            # probe reads. Looked up per probe so it tracks a live change.
            session = runtime.storage.get_session(session_id)
            env = (
                runtime.account_lookup_env(self.id, session.launch_env)
                if session is not None
                else None
            )
            return await probe_codex_status(cwd=cwd, binary=binary, env=env)

        await self.adapter.register_rate_limit_probe(
            session_id, _probe, refresh_interval_seconds=300.0
        )

    async def _register_remote_rate_limit_probe(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        launch_target: SshLaunchTargetConfig,
    ) -> None:
        if self.adapter is None:
            return
        binary = self.remote_executable(launch_target) or "codex"

        async def _probe() -> SessionRateLimitUsage | None:
            # Same reasoning as the local probe above: look up the session's
            # launch_env per probe so it reads the profile's CODEX_HOME.
            session = runtime.storage.get_session(session_id)
            launch_env = session.launch_env if session is not None else None
            return await probe_codex_usage_remote(
                launch_target, binary=binary, launch_env=launch_env
            )

        await self.adapter.register_rate_limit_probe(
            session_id, _probe, refresh_interval_seconds=300.0
        )

    async def _register_rate_limit_probe(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        cwd: str,
        launch_target: SshLaunchTargetConfig | None,
    ) -> None:
        if launch_target is None:
            await self._register_local_rate_limit_probe(runtime, session_id, cwd)
            return
        await self._register_remote_rate_limit_probe(runtime, session_id, launch_target)

    async def refresh_rate_limit_usage(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        launch_target = (
            runtime._find_launch_target(session.launch_target_id)
            if session.launch_target_id
            else None
        )
        await self._register_rate_limit_probe(
            runtime, session.id, session.cwd, launch_target
        )
        # Run the probe inline so the caller's HTTP response carries the
        # post-refresh snapshot — otherwise the response races the WS push
        # from the periodic loop and the UI sees stale data.
        if self.adapter is not None:
            await self.adapter.force_refresh_rate_limit_usage(session.id)

    async def probe_account_rate_limit(
        self,
        runtime: "SessionRuntime",
        launch_target: SshLaunchTargetConfig | None,
        *,
        cwd: str,
        launch_env: dict[str, str] | None = None,
        force: bool = False,
    ) -> SessionRateLimitUsage | None:
        """Fetch the account's current rate-limit snapshot without a session.

        Exposed so the tmux fallback can populate ``rate_limit_usage`` for
        wrapped-codex sessions without wiring them through the structured
        adapter. ``cwd`` is forwarded to the local probe because codex's
        ``/status`` PTY fallback needs a working directory. ``force`` is
        accepted for a uniform probe signature; codex always makes a live
        call (it has no shared TTL cache), so it has no effect here.
        """
        _ = force
        if launch_target is None:
            binary = (
                self._config(runtime).local_bin
                or self.capabilities.cli_binary
                or "codex"
            )
            env = (
                runtime.account_lookup_env(self.id, launch_env)
                if launch_env is not None
                else None
            )
            return await probe_codex_status(cwd=cwd, binary=binary, env=env)
        binary = self.remote_executable(launch_target) or "codex"
        return await probe_codex_usage_remote(
            launch_target, binary=binary, launch_env=launch_env
        )

    def rate_limit_account(
        self, snapshot: SessionRateLimitUsage
    ) -> tuple[str, str] | None:
        """Derive the usage-dashboard ``(account_key, account_label)``.

        Codex rate limits are scoped to the signed-in account; the
        snapshot's ``notes`` carry the account email plus ``plan: <plan>``.
        Returns ``None`` when no email note is present so the dashboard
        falls back to a session-scoped bucket.
        """
        email = _find_email(snapshot.notes)
        if email is None:
            return None
        plan = _find_prefixed(snapshot.notes, _PLAN_PREFIX)
        label = f"{email} · plan: {plan}" if plan else email
        return f"{self.id}:{email}", label

    def create_context_usage_source(
        self, session: SessionRecord, runtime: "SessionRuntime"
    ) -> "ContextUsageSource | None":
        if session.transport != "tmux":
            return None
        from waypoint.backends.codex.usage_source import CodexRolloutUsageSource

        return CodexRolloutUsageSource(
            session.id,
            runtime,
            codex_home=config_dir_for(self.capabilities, session.launch_env),
        )

    def register_routes(self, app: Any, context: Any) -> None:
        return None

    def is_available_for_managed_launch(self, runtime: "SessionRuntime") -> bool:
        return True

    def remote_executable(self, launch_target: SshLaunchTargetConfig) -> str:
        return launch_target.remote_bin_for(self.id, self.capabilities.cli_binary) or ""

    def launch_flags(
        self,
        *,
        model: str | None = None,
        effort: str | None = None,
        permission_mode: str | None = None,
    ) -> list[str]:
        """Build launch-time flags for the interactive Codex CLI."""
        _ = effort
        flags: list[str] = []
        if model:
            flags += ["-m", model]
        if permission_mode == "default":
            flags += ["-a", "on-request", "-s", "workspace-write"]
        elif permission_mode == "full_access":
            flags += ["--dangerously-bypass-approvals-and-sandbox"]
        return flags

    def pregenerate_thread_id(self) -> str | None:
        return None

    def resume_args(self, thread_id: str, prior_args: list[str]) -> list[str]:
        scrubbed = list(prior_args)
        if len(scrubbed) >= 2 and scrubbed[0] == "resume":
            scrubbed = scrubbed[2:]
        return ["resume", thread_id, *scrubbed]

    async def conversation_exists(
        self,
        thread_id: str,
        cwd: str,
        launch_target: SshLaunchTargetConfig | None,
        config_dir: str | None = None,
    ) -> bool:
        # <codex-home>/sessions/YYYY/MM/DD/rollout-*-<uuid>.jsonl.
        # ``config_dir`` (the session's CODEX_HOME, e.g. a switched account
        # profile's) overrides the default ~/.codex.
        _ = cwd
        needle = f"-{thread_id}.jsonl"
        if launch_target is None:
            # The walk covers every rollout the home holds: off the event loop.
            sessions_dir = local_codex_home(config_dir) / "sessions"
            return await run_read(_has_rollout, sessions_dir, needle)
        root = (
            shlex.quote(config_dir) if config_dir else '"${CODEX_HOME:-$HOME/.codex}"'
        )
        stdout = await launch_target.ssh_capture(
            f"ls {root}/sessions/*/*/*/rollout-*{needle} 2>/dev/null | head -n 1",
        )
        return bool(stdout.strip())

    async def _local_thread_home(
        self, runtime: "SessionRuntime", account_profile_id: str | None
    ) -> Path:
        """The Codex home a local thread is deleted from."""
        env = await runtime.discovery_env(self.id, None, account_profile_id)
        return local_codex_home(config_dir_for(self.capabilities, env))

    async def continuing_threads(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> list[ContinuingThread]:
        """The threads whose rollout continues ``thread_id``'s: its own forks."""
        if not _UUID_RE.match(thread_id):
            return []
        if launch_target_id is None:
            home = await self._local_thread_home(runtime, account_profile_id)
            # Profiles that share ``sessions`` each archive into their own folder.
            profiles = resolve_account_profiles(runtime.settings, self.id).values()
            others = [local_codex_home(profile.config_dir) for profile in profiles]
            others.append(await self._local_thread_home(runtime, None))
            return await run_read(local_continuations, home, thread_id, others)
        target = runtime._resolve_launch_target(launch_target_id, self.id)
        if target is None:
            return []
        return await remote_continuations(target, thread_id)

    async def delete_thread(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> bool:
        # Guard against malformed ids: a non-UUID can't match a rollout file
        # and must never be interpolated into the remote shell command.
        if not _UUID_RE.match(thread_id):
            return False
        needle = f"-{thread_id}.jsonl"
        if launch_target_id is None:
            home = await self._local_thread_home(runtime, account_profile_id)
            sessions_dir = home / "sessions"
            if not sessions_dir.is_dir():
                return False
            for entry in sessions_dir.glob("*/*/*/rollout-*.jsonl"):
                if entry.name.endswith(needle):
                    try:
                        entry.unlink()
                    except OSError as exc:
                        log.warning("failed to delete codex rollout %s: %s", entry, exc)
                        return False
                    return True
            return False
        target = runtime._resolve_launch_target(launch_target_id, self.id)
        if target is None:
            return False
        stdout = await target.ssh_capture(
            f'f=$(ls "${{CODEX_HOME:-$HOME/.codex}}/sessions/"*/*/*/rollout-*{needle} '
            '2>/dev/null | head -n 1); [ -n "$f" ] && rm -f "$f" && echo deleted',
        )
        return "deleted" in stdout

    async def terminate_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        # Soft path: runtime.terminate routes through here, so a session
        # whose adapter setup never completed (or was torn down during
        # shutdown) must still be disposable. Mirrors the opencode and
        # claude_code behaviour.
        if self.adapter is not None:
            await self.adapter.terminate_session(session.id)

    def config_dir_readiness(self, config_dir: str) -> ConfigDirReadiness:
        # Codex has no onboarding wizard: "set up" means ``codex login`` has
        # written parseable credentials to ``<CODEX_HOME>/auth.json``. Reported
        # for ``accounts doctor`` only — codex deliberately does not implement
        # ConfigDirValidating (its app-server transport fails fast on an
        # unauthenticated home rather than hanging), so this never guards a
        # launch or switch.
        if codex_auth_present(config_dir):
            return ConfigDirReadiness(ready=True)
        return ConfigDirReadiness(
            ready=False,
            reason=(
                "codex auth.json is missing or unreadable in its config dir; "
                "run 'CODEX_HOME=<dir> codex login' to set it up"
            ),
        )

    def default_config_dir(self) -> str | None:
        return "~/.codex"

    def native_thread_id(self, session: SessionRecord) -> str | None:
        thread_id = session.transport_state.get("thread_id")
        return thread_id if isinstance(thread_id, str) else None

    def native_thread_artifacts(
        self, session: SessionRecord, config_dir: str | None = None
    ) -> list[Path]:
        # Imported lazily to avoid the plugin ↔ usage_source ↔ adapter cycle.
        from waypoint.backends.codex.usage_source import find_codex_rollout

        thread_id = self.native_thread_id(session)
        if thread_id is None:
            return []
        rollout = find_codex_rollout(thread_id, config_dir)
        return [rollout] if rollout is not None else []

    def native_thread_artifact_glob(self, session: SessionRecord) -> str | None:
        # Same needle as conversation_exists: <config_dir>/sessions/*/*/*/rollout-*-<uuid>.jsonl.
        thread_id = self.native_thread_id(session)
        if thread_id is None or not _UUID_RE.match(thread_id):
            return None
        return f"sessions/*/*/*/rollout-*-{thread_id}.jsonl"

    def earlier_transcripts(
        self,
        session: SessionRecord,
        path: str,
        config_dir: str,
        fs: TranscriptFilesystem,
    ) -> list[EarlierTranscript]:
        """A thread's own fork writes a rollout that continues its source's."""
        earlier: list[EarlierTranscript] = []
        seen: set[str] = set()
        while True:
            try:
                base = forking.history_base(fs.lines(path))
            except (OSError, RolloutFormatError) as exc:
                raise TranscriptUnavailableError(f"cannot read {path}: {exc}") from exc
            if base is None:
                return earlier
            thread_id, end = base
            if thread_id in seen or not _UUID_RE.match(thread_id):
                raise TranscriptUnavailableError(
                    f"cannot follow the threads that {path} continues"
                )
            seen.add(thread_id)
            name = f"rollout-*-{thread_id}.jsonl"
            found = fs.matches(config_dir, f"sessions/*/*/*/{name}") or fs.matches(
                config_dir, f"archived_sessions/{name}"
            )
            if not found:
                raise TranscriptUnavailableError(
                    f"the rollout of thread {thread_id}, which this thread "
                    f"continues, is not in {config_dir}"
                )
            path = found[0]
            earlier.insert(0, EarlierTranscript(path, end))

    def on_session_deleted(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        return None

    def validate_permission_mode(self, mode: str | None) -> str | None:
        if mode is None or mode == "":
            return None
        if mode not in CODEX_PERMISSION_MODE_IDS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"unsupported {self.id} permission mode: {mode}; "
                    f"expected one of {', '.join(CODEX_PERMISSION_MODE_IDS)}"
                ),
            )
        return mode

    @property
    def permission_mode_ids(self) -> tuple[str, ...]:
        return CODEX_PERMISSION_MODE_IDS

    def _session_model_for_turn(self, session: SessionRecord) -> str | None:
        if session.model:
            return session.model
        if self.adapter is None:
            return None
        session_model = getattr(self.adapter, "session_model", None)
        if not callable(session_model):
            return None
        return session_model(session.id)

    def _session_effort_for_turn(self, session: SessionRecord) -> str | None:
        if session.effort:
            return session.effort
        if self.adapter is None:
            return None
        session_effort = getattr(self.adapter, "session_effort", None)
        if not callable(session_effort):
            return None
        return session_effort(session.id)

    def turn_params_for(self, session: SessionRecord) -> dict[str, Any] | None:
        return codex_turn_params_for(
            session.permission_mode,
            model=self._session_model_for_turn(session),
            effort=self._session_effort_for_turn(session),
            pre_plan_mode=session.transport_state.get("pre_plan_mode"),
        )

    async def apply_permission_mode(
        self, runtime: "SessionRuntime", session: SessionRecord, mode: str
    ) -> None:
        if mode == CODEX_PLAN_MODE:
            pre_plan_mode = (
                session.permission_mode
                if session.permission_mode != CODEX_PLAN_MODE
                else session.transport_state.get("pre_plan_mode")
            )
            if pre_plan_mode not in CODEX_PERMISSION_PRESETS:
                pre_plan_mode = "default"
            state = {**session.transport_state, "pre_plan_mode": pre_plan_mode}
            runtime.storage.update_session(session.id, transport_state=state)
            return None
        if session.transport_state.get("pre_plan_mode") is not None:
            state = dict(session.transport_state)
            state.pop("pre_plan_mode", None)
            runtime.storage.update_session(session.id, transport_state=state)
        # Codex applies on next turn_start — no protocol round-trip here.
        return None

    async def apply_model(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        model: str | None,
    ) -> None:
        try:
            await self._require_adapter().set_model(session.id, model)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

    async def apply_effort(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        effort: str | None,
    ) -> bool:
        try:
            await self._require_adapter().set_effort(session.id, effort)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        return False  # Codex doesn't surface a system-note for the swap

    def effort_swap_message(self, effort: str | None) -> str:
        return ""  # never published; apply_effort returns False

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
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="side-questions are only supported for Claude sessions",
        )

    async def dismiss_side_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        side_question_id: str,
    ) -> None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="side-questions are only supported for Claude sessions",
        )

    async def answer_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        answer: str,
        tool_use_id: str | None,
        answers: list[dict[str, Any]] | None,
    ) -> SessionRecord:
        """Deliver the answer as a reply-envelope message, which steers the
        running turn or starts a new one."""
        event = runtime.questions.resolve_open(session.id, tool_use_id)
        tool_use_id = event.metadata["tool_use_id"]
        transport = runtime.transport_for(session)
        if transport.has_pending_approval(session):
            # The SDK routes no responses while an approval is open, so the
            # reply would hang until it is resolved.
            raise RefusalError(
                status.HTTP_409_CONFLICT,
                "resolve the pending approval before answering",
                "waiting-on-dialog",
                session_id=session.id,
            )
        tool_input = event.metadata.get("tool_input")
        questions = (
            tool_input.get("questions") if isinstance(tool_input, dict) else None
        )
        reply = build_reply(
            tool_use_id,
            questions if isinstance(questions, list) else [],
            answers,
            answer,
        )
        with runtime.questions.operation(session.id, tool_use_id):
            await transport.send_input(session, reply)
            return await runtime.questions.record_answer(
                session.id, tool_use_id, answer, answers
            )

    def question_liveness(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        tool_use_ids: list[str],
    ) -> dict[str, QuestionLiveness]:
        # A question asked on another thread (a fork's copy of its parent's
        # card) can never be resolved by this thread's agent.
        thread_id = session.transport_state.get("thread_id")
        asked_on = {
            event.metadata["tool_use_id"]: _event_thread_id(event)
            for event in runtime.storage.open_question_events(session.id)
        }
        reachable = (
            QuestionLiveness.UNAVAILABLE
            if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}
            else QuestionLiveness.ACTIONABLE
        )
        liveness: dict[str, QuestionLiveness] = {}
        for tool_use_id in tool_use_ids:
            question_thread = asked_on.get(tool_use_id)
            if question_thread and thread_id and question_thread != thread_id:
                liveness[tool_use_id] = QuestionLiveness.CLOSED
            else:
                liveness[tool_use_id] = reachable
        return liveness

    async def decline_question(
        self, runtime: "SessionRuntime", session: SessionRecord, tool_use_id: str
    ) -> QuestionDecline:
        # Codex is not parked on the question, so there is nothing to send.
        return QuestionDecline.AGENT_IDLE

    async def post_approval(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        return None

    async def approve_plan(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        plan_item_id: str,
        decision: str,
        text: str | None,
    ) -> SessionRecord:
        if session.permission_mode != CODEX_PLAN_MODE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="codex session is not in plan mode",
            )
        if decision not in PLAN_DECISIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unsupported plan decision: {decision}",
            )

        plan = _current_plan_text_for_item(runtime, session.id, plan_item_id)
        if not plan:
            raise RefusalError(
                status.HTTP_400_BAD_REQUEST,
                "codex plan item was not found or is no longer current",
                "request-closed",
                session_id=session.id,
            )

        accept = decision in {"accept", "acceptForSession"}
        # accept: exit plan mode, send approval prompt under restored mode.
        # decline / cancel: stay in plan mode, send rejection prompt under plan mode.
        if accept:
            target_mode = session.transport_state.get("pre_plan_mode")
            if target_mode not in CODEX_PERMISSION_PRESETS:
                target_mode = "default"
            prompt = _format_plan_approval_prompt(plan, text)
        else:
            target_mode = CODEX_PLAN_MODE
            prompt = _format_plan_rejection_prompt(decision, text)

        runtime.storage.update_session(session.id, status=SessionStatus.RUNNING)
        try:
            await self._require_adapter().send_input(
                session.id,
                prompt,
                turn_params=codex_turn_params_for(
                    target_mode,
                    model=self._session_model_for_turn(session),
                    effort=self._session_effort_for_turn(session),
                    pre_plan_mode=session.transport_state.get("pre_plan_mode"),
                ),
            )
        except Exception as exc:  # noqa: BLE001
            runtime.storage.restore_status(session)
            raise input_http_error(exc) from exc

        if accept:
            await runtime.set_permission_mode(session.id, target_mode)
            running = runtime.storage.update_session(
                session.id, status=SessionStatus.RUNNING
            )
            await runtime._record_system_event(
                session.id,
                f"Plan approved; exited plan mode ({target_mode})",
                status=SessionStatus.RUNNING,
                metadata={"plan_item_id": plan_item_id, "plan_decision": decision},
            )
            return running

        running = runtime.storage.update_session(
            session.id, status=SessionStatus.RUNNING
        )
        rejection_label = "declined" if decision == "decline" else "cancelled"
        await runtime._record_system_event(
            session.id,
            f"Plan {rejection_label}; staying in plan mode",
            status=SessionStatus.RUNNING,
            metadata={"plan_item_id": plan_item_id, "plan_decision": decision},
        )
        return running

    def pending_plan_approval(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> PendingPlanApproval | None:
        if session.permission_mode != CODEX_PLAN_MODE:
            return None
        current = _current_plan(runtime, session.id)
        if current is None:
            return None
        # A fork copies its parent's events, plans included; this thread never
        # asked for a plan copied from the parent's.
        thread_id = session.transport_state.get("thread_id")
        plan_thread = _event_thread_id(current.event)
        if plan_thread and thread_id and plan_thread != thread_id:
            return None
        return PendingPlanApproval(
            plan_id=current.plan_id,
            text=current.text,
            decisions=PLAN_DECISIONS,
            supports_note=True,
            availability=(
                "starting" if session.status is SessionStatus.STARTING else "actionable"
            ),
            created_at=current.event.ts,
            sequence=current.event.sequence,
        )

    def affects_plan_approval(self, event: EventRecord) -> bool:
        return (
            event.metadata.get("item_type") == "plan"
            or event.metadata.get("plan_decision") is not None
        )

    def restore_lane(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> str | None:
        # App-servers of one Codex home that start at once race on its state
        # databases. Each launch target has its own homes.
        home = config_dir_for(self.capabilities, session.launch_env)
        if session.launch_target_id is None:
            home = str(local_codex_home(home))
        return f"codex:{session.launch_target_id or ''}:{home or ''}"

    def stream_mark(self, metadata: Mapping[str, Any]) -> StreamMark:
        return stream_mark(metadata)

    def turn_note(self, metadata: Mapping[str, Any]) -> TurnDiffNote | None:
        return turn_diff_note(metadata)

    def slim_note(self, metadata: Mapping[str, Any]) -> SlimmedNote | None:
        return slim_turn_diff_note(metadata)

    def split_result_pictures(
        self, text: str, metadata: Mapping[str, Any]
    ) -> PictureSplit | None:
        return split_result_pictures(text, metadata)

    async def maybe_handle_input(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        request: SessionInputRequest,
    ) -> SessionRecord | None:
        invocation = request.command
        if (
            invocation is not None
            and invocation.dispatch == CompletionDispatch.STRUCTURED_SKILL
        ):
            path = invocation.metadata.get("path")
            if not isinstance(path, str) or not path:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="selected Codex skill is missing a SKILL.md path",
                )
            items: list[dict[str, Any]] = [
                {"type": "skill", "name": invocation.name, "path": path}
            ]
            if invocation.arguments:
                items.append({"type": "text", "text": invocation.arguments})
            updated = runtime.storage.update_session(
                session.id, status=SessionStatus.RUNNING
            )
            await runtime._record_user_event(
                session.id,
                request.text,
                submit=request.submit,
                status=session.status,
            )
            try:
                await self._require_adapter().send_input_items(
                    session.id,
                    items,
                    turn_params=self.turn_params_for(updated),
                )
            except Exception as exc:  # noqa: BLE001
                runtime.storage.restore_status(session)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(exc),
                ) from exc
            return updated

        command = request.text.strip()
        command_parts = command.split(None, 1)
        command_name = command_parts[0].lower() if command_parts else ""
        if command_name == "/status":
            await runtime._record_user_event(
                session.id,
                request.text,
                submit=request.submit,
                status=session.status,
            )
            await runtime._record_system_event(
                session.id,
                _format_codex_status(session),
                status=session.status,
                metadata={"builtin_command": "/status"},
            )
            return runtime.get_session(session.id)

        if command_name == "/plan":
            plan_prompt = command_parts[1].strip() if len(command_parts) > 1 else ""
            updated = await runtime.set_permission_mode(session.id, CODEX_PLAN_MODE)
            await runtime._record_user_event(
                session.id,
                request.text,
                submit=request.submit,
                status=session.status,
            )
            if not plan_prompt:
                await runtime._record_system_event(
                    session.id,
                    "Switched Codex to plan mode",
                    status=session.status,
                    metadata={"builtin_command": "/plan"},
                )
                return updated

            running = runtime.storage.update_session(
                session.id, status=SessionStatus.RUNNING
            )
            try:
                await self._require_adapter().send_input(
                    session.id,
                    plan_prompt,
                    turn_params=self.turn_params_for(running),
                )
            except Exception as exc:  # noqa: BLE001
                runtime.storage.restore_status(updated)
                raise input_http_error(exc) from exc
            return running

        # Codex's app-server doesn't parse user text as control commands.
        # `/compact` takes effect through the thread/compact/start RPC; other
        # slash commands are left to the model unless Waypoint handles them
        # explicitly above.
        if command_name != "/compact":
            return None
        adapter = self._require_adapter()
        try:
            adapter.begin_compaction(session.id)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        # Recorded before the compaction starts, so its own settle to idle
        # always lands after this RUNNING write.
        try:
            await runtime._record_user_event(
                session.id,
                request.text,
                submit=request.submit,
                status=session.status,
            )
            await runtime._record_system_event(
                session.id,
                "Compacting codex thread…",
                status=SessionStatus.RUNNING,
                metadata={"builtin_command": "/compact"},
            )
            running = runtime.storage.update_session(
                session.id, status=SessionStatus.RUNNING
            )
        except BaseException:
            adapter.abandon_compaction(session.id)
            raise
        await adapter.compact_thread(session.id, reserved=True)
        return running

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
        thread_id = session.transport_state.get("thread_id")
        if not thread_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="codex session has no thread id to fork from",
            )
        cut = plan.cut if plan is not None else None

        if (
            session.launch_target_id
            and runtime._find_launch_target(session.launch_target_id) is None
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"codex session launch target {session.launch_target_id} is no longer configured",
            )

        effective_cli_args = self._effective_args(
            runtime, session.launch_target_id, session.args
        )
        effective_config_overrides = self._effective_config_overrides(
            runtime, session.launch_target_id, session.config_overrides
        )
        process_env = runtime._agent_process_env(
            self.id, session.launch_env, session_id=new_session_id
        )

        launch: dict[str, Any] = {
            "client_factory_override": self.client_factory(
                runtime,
                session.launch_target_id,
                custom_args=effective_cli_args,
                custom_config_overrides=effective_config_overrides,
                launch_env=process_env,
            ),
            "model": session.model,
            "effort": session.effort,
            "custom_args": effective_cli_args,
            "config_overrides": effective_config_overrides,
            "launch_env": process_env,
        }
        adapter = self._require_adapter()
        try:
            if isinstance(cut, CodexStart):
                new_thread_id = await adapter.start_session(
                    new_session_id, session.cwd, **launch
                )
                await adapter.inject_items(new_session_id, cut.items)
            else:
                if isinstance(cut, CodexCut):
                    launch["last_turn_id"] = cut.turn_id
                new_thread_id = await adapter.fork_session(
                    new_session_id, session.cwd, thread_id, **launch
                )
        except CodexItemsRefusedError as exc:
            raise refused(
                "cannot start a fork at that message: Codex did not take the "
                f"copied conversation ({exc}), which a newer Codex may have changed"
            ) from exc
        except Exception as exc:  # noqa: BLE001
            log.exception(
                "codex fork failed",
                extra={
                    "session_id": session.id,
                    "thread_id": thread_id,
                    "cwd": session.cwd,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

        now = datetime.now(UTC)
        raw_log.touch(exist_ok=True)
        forked_transport_state: dict[str, Any] = {"thread_id": new_thread_id}
        pre_plan_mode = session.transport_state.get("pre_plan_mode")
        if pre_plan_mode is not None:
            forked_transport_state["pre_plan_mode"] = pre_plan_mode

        new_session = SessionRecord(
            id=new_session_id,
            backend=self.id,
            source=SessionSource.MANAGED,
            transport=self.transport_id,
            title=title,
            cwd=session.cwd,
            launch_target_id=session.launch_target_id,
            repo_name=session.repo_name,
            branch=session.branch,
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(raw_log),
            structured_log_path=str(structured_log),
            transport_state=forked_transport_state,
            permission_mode=session.permission_mode,
            model=session.model,
            effort=session.effort,
            args=session.args,
            config_overrides=session.config_overrides,
            launch_env=session.launch_env,
            account_profile_id=session.account_profile_id,
            account_profile_label=session.account_profile_label,
        )
        try:
            runtime.storage.create_session(new_session)
            await runtime.clone_transcript(session.id, new_session_id, plan)
            if isinstance(cut, CodexStart):
                # What was copied in is in no turn of the new thread.
                runtime.storage.set_conversation_from(
                    new_session_id, runtime.storage.next_sequence(new_session_id)
                )
            await self._register_rate_limit_probe(
                runtime,
                new_session_id,
                session.cwd,
                runtime._find_launch_target(session.launch_target_id),
            )
            await runtime.record_fork_note(
                new_session_id,
                session,
                self.format_restore_message(
                    runtime, session.cwd, session.launch_target_id
                )
                + f" (forked from {session.title or session.id})",
                plan,
            )
        except BaseException:
            await adapter.discard_session(new_session_id)
            raise
        return runtime.get_session(new_session_id)

    async def fork_options(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> ForkOptions:
        takes_a_cut = await self._takes_a_cut(runtime, session)
        options = ForkOptions()
        if takes_a_cut:
            floor = runtime.storage.conversation_from(session.id)
            options.messages = ForkMessagesOption(from_sequence=floor or 1)
        events = await asyncio.to_thread(
            runtime.storage.compaction_trace, session.id, self.compaction_note
        )
        if compaction := noted_compaction(events, self.compaction_note):
            compaction.ends = compaction.ends and takes_a_cut
            options.compaction = compaction
        return options

    async def plan_fork(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        start: ForkFromCompaction | ForkFromMessage | None,
        end: ForkEnd | None,
    ) -> ForkPlan:
        # Only an end, or a start at a message, needs a cut: every Codex forks a
        # whole thread.
        chosen = end is not None or isinstance(start, ForkFromMessage)
        if chosen and not await self._takes_a_cut(runtime, session):
            raise refused(
                "this Codex forks only the whole thread; choosing where a fork "
                "starts or ends needs 0.143.0 or newer"
            )
        thread = await self._read_session_thread(runtime, session, include_turns=True)
        turns = thread.turns
        point = forking.last_compaction(turns)
        events = await asyncio.to_thread(runtime.storage.list_events, session.id)
        # What a thread was given stands before its first turn (see ``fork_session``).
        given = runtime.storage.conversation_from(session.id)
        turn_map = await asyncio.to_thread(
            map_events,
            events,
            forking.agent_turns(turns),
            compaction=CompactionCommand(self.compact_command, self.compaction_note),
            keys_of=forking.codex_keys,
            conversation_from=given,
            carried=True,
        )
        planned = plan_turns(
            turn_map,
            start,
            end,
            compaction=point,
            compacted=forking.compacted_turns(turns),
            running=forking.is_running(turns),
        )
        plan = planned.plan
        if plan.kind == "nothing":
            return plan
        cut: CodexCut | CodexStart | None = None
        # The thread's own fork also takes what stands before its first turn.
        if plan.kind == "message" and (planned.first or turn_map.carries_over):
            until = len(turns) - 1 if planned.last is None else planned.last
            kept = turns[planned.first : until + 1]
            cut = CodexStart(
                await self._read_items(runtime, session, thread, [t.id for t in kept])
            )
        elif planned.last == BEFORE:
            cut = CodexStart(await self._read_items(runtime, session, thread, None))
        elif planned.last is not None:
            cut = CodexCut(turns[planned.last].id)
        if plan.kind != "compaction":
            return replace(plan, cut=cut)
        made = await self._read_summary(runtime, session, thread)
        return replace(
            plan,
            cut=cut,
            summary=made.text if made else None,
            keeps_more=bool(made and made.keeps_messages),
        )

    async def _read_items(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        thread: Any,
        turn_ids: Sequence[str] | None,
    ) -> tuple[dict[str, Any], ...]:
        if not thread.path:
            raise refused("the thread has no rollout to copy from")
        try:
            return await asyncio.to_thread(
                forking.read_items,
                await self._history_parts(runtime, session, thread),
                runtime._find_launch_target(session.launch_target_id),
                turn_ids,
            )
        except RolloutFormatError as exc:
            raise unknown_format("rollout", str(exc), "Codex") from exc
        except (OSError, TranscriptUnavailableError) as exc:
            raise refused(f"cannot read the thread's rollout: {exc}") from exc

    async def _history_parts(
        self, runtime: "SessionRuntime", session: SessionRecord, thread: Any
    ) -> list[forking.RolloutPart]:
        """The rollout files that hold ``thread``'s history, the oldest first."""
        launch_target = runtime._find_launch_target(session.launch_target_id)
        parts = [forking.RolloutPart(str(thread.path))]
        seen: set[str] = set()
        while base := await asyncio.to_thread(
            forking.history_base, transcript_lines(parts[0].path, launch_target)
        ):
            thread_id, end = base
            if thread_id in seen:
                raise RolloutFormatError("its history goes round in a circle")
            seen.add(thread_id)
            earlier = await self._read_thread(
                runtime,
                thread_id,
                session.launch_target_id,
                launch_env=session.launch_env,
            )
            if not earlier.path:
                raise RolloutFormatError("a thread it continues has no rollout")
            parts.insert(0, forking.RolloutPart(str(earlier.path), end))
        return parts

    async def _read_summary(
        self, runtime: "SessionRuntime", session: SessionRecord, thread: Any
    ) -> CompactionSummary | None:
        if not thread.path:
            return None
        try:
            parts = await self._history_parts(runtime, session, thread)
        except (OSError, TranscriptUnavailableError, RolloutFormatError, HTTPException):
            return None
        return await asyncio.to_thread(
            forking.read_summary,
            parts,
            runtime._find_launch_target(session.launch_target_id),
        )

    async def compaction_summary(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> CompactionSummary | None:
        thread = await self._read_session_thread(runtime, session, include_turns=False)
        return await self._read_summary(runtime, session, thread)

    async def _read_session_thread(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        *,
        include_turns: bool,
    ) -> Any:
        thread_id = session.transport_state.get("thread_id")
        if not thread_id:
            raise refused("the session has no Codex thread")
        return await self._read_thread(
            runtime,
            thread_id,
            session.launch_target_id,
            include_turns=include_turns,
            launch_env=session.launch_env,
        )

    async def _takes_a_cut(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> bool:
        if session.launch_target_id:
            launch_target = runtime._find_launch_target(session.launch_target_id)
            if launch_target is None:
                return False
            return await self._versions.takes_a_cut(
                None,
                launch_target,
                launch_target.remote_bin_for(self.id, self.capabilities.cli_binary),
            )
        configured = self._config(runtime).local_bin
        try:
            local_bin = _resolve_local_binary(configured) if configured else None
        except FileNotFoundError:
            return False
        return await self._versions.takes_a_cut(local_bin, None, None)

    async def restore_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        thread_id = session.transport_state.get("thread_id")
        if not thread_id:
            runtime.storage.update_session(session.id, status=SessionStatus.EXITED)
            await runtime._record_system_event(
                session.id,
                "Codex session has no thread id; marking exited",
                status=SessionStatus.EXITED,
            )
            return
        if (
            session.launch_target_id
            and runtime._find_launch_target(session.launch_target_id) is None
        ):
            runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
            await runtime._record_system_event(
                session.id,
                f"Codex session launch target {session.launch_target_id} is no longer configured",
                status=SessionStatus.ERROR,
            )
            return
        launch_target = runtime._find_launch_target(session.launch_target_id)
        if not await self.conversation_exists(
            thread_id,
            session.cwd,
            launch_target,
            config_dir=config_dir_for(self.capabilities, session.launch_env),
        ):
            if runtime._has_durable_conversation(session.id):
                runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
                await runtime._record_system_event(
                    session.id,
                    "Codex session restore failed: the native rollout is missing "
                    "for a session with recorded conversation events",
                    status=SessionStatus.ERROR,
                )
                return
            await self.restart_unpersisted_session(runtime, session)
            return
        effective_cli_args = self._effective_args(
            runtime, session.launch_target_id, session.args
        )
        effective_config_overrides = self._effective_config_overrides(
            runtime, session.launch_target_id, session.config_overrides
        )
        process_env = runtime._agent_process_env(
            self.id, session.launch_env, session_id=session.id
        )
        try:
            await self._require_adapter().restore_session(
                session.id,
                session.cwd,
                thread_id,
                self.client_factory(
                    runtime,
                    session.launch_target_id,
                    custom_args=effective_cli_args,
                    custom_config_overrides=effective_config_overrides,
                    launch_env=process_env,
                ),
                model=session.model,
                effort=session.effort,
                custom_args=effective_cli_args,
                config_overrides=effective_config_overrides,
                launch_env=process_env,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception(
                "codex restore failed",
                extra={
                    "session_id": session.id,
                    "thread_id": thread_id,
                    "cwd": session.cwd,
                },
            )
            runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
            await runtime._record_system_event(
                session.id,
                f"Codex session restore failed: {exc}",
                status=SessionStatus.ERROR,
            )
            return
        await self._register_rate_limit_probe(
            runtime,
            session.id,
            session.cwd,
            runtime._find_launch_target(session.launch_target_id),
        )
        await runtime._record_system_event(
            session.id,
            self.format_restore_message(runtime, session.cwd, session.launch_target_id),
            status=SessionStatus.IDLE,
        )

    async def restart_unpersisted_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Start a new Codex thread after a safe unpersisted profile switch."""
        if (
            session.launch_target_id
            and runtime._find_launch_target(session.launch_target_id) is None
        ):
            runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
            await runtime._record_system_event(
                session.id,
                f"Codex session launch target {session.launch_target_id} is no longer configured",
                status=SessionStatus.ERROR,
            )
            return
        effective_cli_args = self._effective_args(
            runtime, session.launch_target_id, session.args
        )
        effective_config_overrides = self._effective_config_overrides(
            runtime, session.launch_target_id, session.config_overrides
        )
        process_env = runtime._agent_process_env(
            self.id, session.launch_env, session_id=session.id
        )
        try:
            thread_id = await self._require_adapter().start_session(
                session.id,
                session.cwd,
                self.client_factory(
                    runtime,
                    session.launch_target_id,
                    custom_args=effective_cli_args,
                    custom_config_overrides=effective_config_overrides,
                    launch_env=process_env,
                ),
                model=session.model,
                effort=session.effort,
                custom_args=effective_cli_args,
                config_overrides=effective_config_overrides,
                launch_env=process_env,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception(
                "codex fresh-thread restart failed",
                extra={"session_id": session.id, "cwd": session.cwd},
            )
            runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
            await runtime._record_system_event(
                session.id,
                f"Codex fresh-thread restart failed: {exc}",
                status=SessionStatus.ERROR,
            )
            return
        runtime.storage.update_session(
            session.id,
            transport_state={**session.transport_state, "thread_id": thread_id},
            status=SessionStatus.IDLE,
        )
        await self._register_rate_limit_probe(
            runtime,
            session.id,
            session.cwd,
            runtime._find_launch_target(session.launch_target_id),
        )
        await runtime._record_system_event(
            session.id,
            "Codex started a fresh thread because the previous thread had no "
            "persisted transcript",
            status=SessionStatus.IDLE,
        )

    def format_start_message(
        self,
        cwd: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> str:
        if launch_target is not None:
            return (
                f"Codex app-server session started via SSH target {launch_target.name} "
                f"on {launch_target.ssh_destination} ({cwd or launch_target.default_cwd})"
            )
        return "Codex app-server session started"

    def format_restore_message(
        self,
        runtime: "SessionRuntime",
        cwd: str | None,
        launch_target_id: str | None,
    ) -> str:
        launch_target = runtime._find_launch_target(launch_target_id)
        if launch_target is not None:
            return (
                f"Codex session restored via SSH target {launch_target.name} "
                f"on {launch_target.ssh_destination} ({cwd or launch_target.default_cwd})"
            )
        return "Codex session restored from previous backend process"

    def format_import_message(
        self,
        cwd: str,
        launch_target: SshLaunchTargetConfig | None,
    ) -> str:
        if launch_target is not None:
            return (
                f"Imported stored Codex thread via SSH target {launch_target.name} "
                f"on {launch_target.ssh_destination} ({cwd})"
            )
        return f"Imported stored Codex thread ({cwd})"

    # Filename UUID matches the trailing ``<uuid>`` in
    # ``rollout-YYYY-MM-DDThh-mm-ss-<UUID>.jsonl``.
    _ROLLOUT_UUID_RE = re.compile(
        r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-"
        r"(" + _UUID_PATTERN + r")\.jsonl$"
    )

    async def capture_thread_id(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        cwd: str,
        since: datetime,
        launch_target: SshLaunchTargetConfig | None,
    ) -> None:
        # Give up after this many seconds of polling; if the user never
        # interacted, there's no thread to resume and a fresh launch on
        # reconnect is the correct behavior anyway.
        DEADLINE = 30 * 60  # 30 minutes
        # Polling interval: local fs is cheap, but the remote variant
        # opens an SSH connection per tick, so back off there.
        POLL_INTERVAL = 2.0 if launch_target is None else 10.0
        elapsed = 0.0
        # Scope the local search to the session's profile CODEX_HOME; the CLI
        # writes the rollout there, so reading the default ~/.codex would never
        # find it (thread id never captured → the session can't resume).
        watched = runtime.storage.get_session(session_id)
        config_dir = (
            config_dir_for(self.capabilities, watched.launch_env)
            if watched is not None
            else None
        )
        try:
            while elapsed < DEADLINE:
                # Probe before sleeping so we don't waste POLL_INTERVAL
                # in the case where the user has already typed and the
                # rollout file exists when this watcher starts.
                if launch_target is None:
                    uuid_found = self._find_codex_thread_id_local(
                        cwd, since, config_dir
                    )
                else:
                    uuid_found = await self._find_codex_thread_id_remote(
                        cwd, since, launch_target
                    )
                if uuid_found is not None:
                    session = runtime.storage.get_session(session_id)
                    if session is None:
                        return
                    state = dict(session.transport_state or {})
                    if state.get("thread_id"):
                        return
                    state["thread_id"] = uuid_found
                    runtime.storage.update_session(session_id, transport_state=state)
                    return
                await asyncio.sleep(POLL_INTERVAL)
                elapsed += POLL_INTERVAL
        except asyncio.CancelledError:
            raise
        except Exception:
            # The watcher is best-effort. Don't crash the session over
            # a missing rollout file or a JSON decode hiccup.
            return
        finally:
            runtime._thread_id_watchers.pop(session_id, None)

    def _find_codex_thread_id_local(
        self, cwd: str, since: datetime, config_dir: str | None = None
    ) -> str | None:
        codex_home = local_codex_home(config_dir)
        sessions_dir = codex_home / "sessions"
        if not sessions_dir.is_dir():
            return None
        since_ts = since.timestamp()
        best: tuple[float, str] | None = None
        for entry in sessions_dir.glob("*/*/*/rollout-*.jsonl"):
            try:
                stat = entry.stat()
            except OSError:
                continue
            if stat.st_mtime < since_ts - 5:
                continue
            match = self._ROLLOUT_UUID_RE.search(entry.name)
            if not match:
                continue
            if not self._codex_rollout_matches_cwd(entry, cwd):
                continue
            if best is None or stat.st_mtime > best[0]:
                best = (stat.st_mtime, match.group(1))
        return best[1] if best else None

    async def _find_codex_thread_id_remote(
        self,
        cwd: str,
        since: datetime,
        launch_target: SshLaunchTargetConfig,
    ) -> str | None:
        # Single SSH round-trip: list candidate rollout files and emit
        # the filename + first JSONL line per file, tab-separated. The
        # remote shell does the globbing; we filter in Python so the
        # cwd-matching logic stays identical to the local path.
        remote_cmd = (
            'for f in "${CODEX_HOME:-$HOME/.codex}/sessions/"*/*/*/rollout-*.jsonl; '
            "do "
            '[ -f "$f" ] || continue; '
            'printf "%s\\t" "$f"; '
            'head -n1 "$f" 2>/dev/null; '
            'printf "\\n"; '
            "done 2>/dev/null"
        )
        stdout = await launch_target.ssh_capture(remote_cmd)
        if not stdout:
            return None

        since_ts = since.timestamp()
        best: tuple[float, str] | None = None
        for line in stdout.splitlines():
            path, sep, header = line.partition("\t")
            if not sep or not header.strip():
                continue
            # Filename embeds the timestamp the rollout was opened at;
            # use that to filter out files older than the watcher start
            # (no need for a stat round-trip).
            match = self._ROLLOUT_UUID_RE.search(path)
            if not match:
                continue
            ts = self._parse_rollout_timestamp(path)
            if ts is not None and ts < since_ts - 5:
                continue
            try:
                payload = json.loads(header.strip())
            except (json.JSONDecodeError, ValueError):
                continue
            if not self._payload_cwd_matches(payload, cwd):
                continue
            score = ts if ts is not None else since_ts
            if best is None or score > best[0]:
                best = (score, match.group(1))
        return best[1] if best else None

    @staticmethod
    def _parse_rollout_timestamp(path: str) -> float | None:
        """Extract the YYYY-MM-DDThh-mm-ss prefix from a rollout filename.

        Codex writes the filename component in UTC
        (``rollout/src/metadata.rs::parse_timestamp_to_utc``); building
        an aware UTC datetime keeps comparisons against the watcher's
        ``since`` (also UTC) consistent on non-UTC controllers.
        """
        match = re.search(
            r"rollout-(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})-", path
        )
        if not match:
            return None
        try:
            return datetime(
                int(match.group(1)),
                int(match.group(2)),
                int(match.group(3)),
                int(match.group(4)),
                int(match.group(5)),
                int(match.group(6)),
                tzinfo=UTC,
            ).timestamp()
        except ValueError:
            return None

    @staticmethod
    def _payload_cwd_matches(payload: Any, cwd: str) -> bool:
        for candidate in (
            payload.get("payload") if isinstance(payload, dict) else None,
            payload if isinstance(payload, dict) else None,
        ):
            if not isinstance(candidate, dict):
                continue
            recorded = candidate.get("cwd")
            if isinstance(recorded, str) and recorded == cwd:
                return True
        return False

    @classmethod
    def _codex_rollout_matches_cwd(cls, path: Path, cwd: str) -> bool:
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as fh:
                first_line = fh.readline()
        except OSError:
            return False

        try:
            payload = json.loads(first_line)
        except (json.JSONDecodeError, ValueError):
            return False
        # SessionMeta is either nested under "payload" or at the top
        # level depending on Codex's rollout schema version. The
        # ``_payload_cwd_matches`` helper checks both.
        return cls._payload_cwd_matches(payload, cwd)

    # --- launch / discovery helpers ----------------------------------

    def _config(self, runtime: "SessionRuntime") -> CodexPluginConfig:
        config = runtime.settings.plugin_config(self.id)
        assert isinstance(config, CodexPluginConfig)
        return config

    def _effective_args(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None,
        custom_args: list[str],
    ) -> list[str]:
        """Yaml-derived raw cli_args (target if set, else global) + per-session args."""
        if launch_target_id:
            launch_target = runtime._find_launch_target(launch_target_id)
            if launch_target:
                target_config = launch_target.plugin_config(self.id)
                if target_config:
                    return list(target_config.cli_args) + list(custom_args)
            return list(custom_args)
        return list(self._config(runtime).cli_args) + list(custom_args)

    def _effective_config_overrides(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None,
        custom_overrides: list[str],
    ) -> list[str]:
        """Yaml-derived ``--config K=V`` overrides + per-session overrides."""
        if launch_target_id:
            launch_target = runtime._find_launch_target(launch_target_id)
            if launch_target:
                target_config = launch_target.plugin_config(self.id)
                if target_config is not None and isinstance(
                    target_config, CodexLaunchTargetConfig
                ):
                    return list(target_config.config_overrides) + list(custom_overrides)
            return list(custom_overrides)
        return list(self._config(runtime).config_overrides) + list(custom_overrides)

    def client_factory(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None,
        custom_args: list[str] | None = None,
        custom_config_overrides: list[str] | None = None,
        launch_env: dict[str, str] | None = None,
    ) -> ClientFactory | None:
        launch_target = runtime._find_launch_target(launch_target_id)
        if launch_target is None:
            configured_bin = self._config(runtime).local_bin
            try:
                resolved_bin = (
                    _resolve_local_binary(configured_bin) if configured_bin else None
                )
            except FileNotFoundError as exc:
                raise FileNotFoundError(
                    f"codex local_bin not found: {configured_bin!r}"
                ) from exc
            return _apply_codex_args(
                None,
                tuple(custom_args or ()),
                tuple(custom_config_overrides or ()),
                launch_env,
                local_bin=resolved_bin,
            )
        return build_remote_codex_client_factory(
            launch_target,
            cli_args=tuple(custom_args or ()),
            config_overrides=tuple(custom_config_overrides or ()),
            launch_env=launch_env,
        )

    def client_cwd(
        self, runtime: "SessionRuntime", launch_target_id: str | None
    ) -> str:
        launch_target = runtime._find_launch_target(launch_target_id)
        if launch_target is not None:
            return launch_target.default_cwd
        return str(Path(runtime.settings.default_cwd).expanduser())

    async def run_client_operation(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None,
        operation: Callable[[CodexClient], Awaitable[Any]],
        launch_env: dict[str, str] | None = None,
    ) -> Any:
        default_cwd = self.client_cwd(runtime, launch_target_id)
        client_factory: ClientFactory = (
            self.client_factory(runtime, launch_target_id, launch_env=launch_env)
            or default_client_factory
        )
        client = client_factory(default_cwd, _deny_approval)
        try:
            await asyncio.to_thread(client.start)
            await asyncio.to_thread(client.initialize)
            return await operation(client)
        finally:
            with suppress(Exception):
                await asyncio.to_thread(client.close)

    async def _read_thread(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None,
        *,
        include_turns: bool = False,
        launch_env: dict[str, str] | None = None,
    ) -> Any:
        runtime._resolve_launch_target(launch_target_id, self.id)

        async def operation(client: CodexClient) -> Any:
            response = await asyncio.to_thread(
                client.thread_read, thread_id, include_turns
            )
            return response.thread

        try:
            return await self.run_client_operation(
                runtime, launch_target_id, operation=operation, launch_env=launch_env
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"failed to read codex thread: {exc}",
            ) from exc

    async def _read_subagent_reports(
        self,
        runtime: "SessionRuntime",
        sources: list[ReportSource],
        launch_target_id: str | None,
        launch_env: dict[str, str] | None,
    ) -> dict[ReportSource, str | None]:
        """Each subagent's report, read from its own thread; ``None`` when the
        read fails or times out."""
        if not sources:
            return {}
        # Responses route by request id, so reads share one client. The
        # semaphore starts each read's deadline only once a worker is free.
        reader = concurrent.futures.ThreadPoolExecutor(
            max_workers=_IMPORT_REPORT_READS,
            thread_name_prefix="codex-subagent-report",
        )
        slots = asyncio.Semaphore(_IMPORT_REPORT_READS)
        timed_out = False

        async def read(client: CodexClient, source: ReportSource) -> str | None:
            nonlocal timed_out
            async with slots:
                if timed_out:
                    # The app-server stopped answering; a later read would
                    # only wait out its own deadline.
                    return None
                try:
                    return await read_report_within_deadline(reader, client, source)
                except ReportReadTimeout:
                    timed_out = True
                    return None

        async def operation(client: CodexClient) -> dict[ReportSource, str | None]:
            reports = await asyncio.gather(
                *(read(client, source) for source in sources)
            )
            return dict(zip(sources, reports, strict=True))

        try:
            result: dict[ReportSource, str | None] = await self.run_client_operation(
                runtime, launch_target_id, operation=operation, launch_env=launch_env
            )
        except Exception:  # noqa: BLE001
            log.warning("codex subagent reports unavailable on import", exc_info=True)
            return {}
        finally:
            reader.shutdown(wait=False, cancel_futures=True)
        return result

    def _find_imported_session(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None,
    ) -> SessionRecord | None:
        for session in runtime.storage.list_sessions():
            if session.backend != self.id:
                continue
            if session.transport_state.get("thread_id") != thread_id:
                continue
            if session.launch_target_id != launch_target_id:
                continue
            return session
        return None

    def _thread_summary(self, thread: Any) -> CodexThreadSummary:
        cwd = _thread_cwd(thread)
        return CodexThreadSummary(
            id=thread.id,
            title=_thread_title(thread),
            cwd=cwd,
            repo_name=_thread_repo_name(thread),
            branch=_thread_branch(thread),
            preview=(thread.preview or "").strip() or None,
            created_at=datetime.fromtimestamp(thread.created_at, UTC),
            updated_at=datetime.fromtimestamp(thread.updated_at, UTC),
        )

    async def list_threads(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> list[CodexThreadSummary]:
        launch_target = runtime._resolve_launch_target(launch_target_id, self.id)
        env = await runtime.discovery_env(self.id, launch_target, account_profile_id)
        imported: set[tuple[str | None, str]] = set()
        for session in runtime.storage.list_sessions():
            if session.backend != self.id:
                continue
            thread_id = session.transport_state.get("thread_id")
            if not thread_id:
                continue
            imported.add((session.launch_target_id, thread_id))

        async def operation(client: CodexClient) -> list[Any]:
            threads: list[Any] = []
            cursor: str | None = None
            while True:
                response = await asyncio.to_thread(
                    client.thread_list,
                    {"archived": False, "cursor": cursor, "limit": 100},
                )
                threads.extend(response.data)
                if response.next_cursor is None:
                    return threads
                cursor = response.next_cursor

        threads = await self.run_client_operation(
            runtime, launch_target_id, operation=operation, launch_env=env
        )
        summaries = [
            self._thread_summary(thread)
            for thread in threads
            if not thread.ephemeral and (launch_target_id, thread.id) not in imported
        ]
        return sorted(summaries, key=lambda thread: thread.updated_at, reverse=True)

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
        raw_log.touch(exist_ok=True)
        now = datetime.now(UTC)
        session = SessionRecord(
            id=session_id,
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
            spawner_session_id=request.spawner_session_id,
            permission_mode=permission_mode,
            model=resolved_model,
            effort=resolved_effort,
            args=list(request.args),
            config_overrides=list(request.config_overrides),
            launch_env=request.launch_env,
        )
        runtime.storage.create_session(session)
        effective_cli_args = self._effective_args(
            runtime, session.launch_target_id, request.args
        )
        effective_config_overrides = self._effective_config_overrides(
            runtime, session.launch_target_id, request.config_overrides
        )
        process_env = runtime._agent_process_env(
            self.id, session.launch_env, session_id=session.id
        )
        try:
            thread_id = await self._require_adapter().start_session(
                session_id,
                request.cwd,
                self.client_factory(
                    runtime,
                    session.launch_target_id,
                    custom_args=effective_cli_args,
                    custom_config_overrides=effective_config_overrides,
                    launch_env=process_env,
                ),
                model=resolved_model,
                effort=resolved_effort,
                custom_args=effective_cli_args,
                config_overrides=effective_config_overrides,
                launch_env=process_env,
            )
        except Exception:
            runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
            raise
        runtime.storage.update_session(
            session.id,
            transport_state={**session.transport_state, "thread_id": thread_id},
            status=SessionStatus.IDLE,
        )
        await self._register_rate_limit_probe(
            runtime, session.id, session.cwd, launch_target
        )
        await runtime._record_system_event(
            session.id,
            self.format_start_message(request.cwd, launch_target),
            status=SessionStatus.IDLE,
        )
        return runtime.get_session(session.id)

    async def import_thread(
        self,
        runtime: "SessionRuntime",
        request: CodexThreadImportRequest,
        *,
        agent: str | None = None,
    ) -> SessionRecord:
        backend = agent or self.id
        launch_target = runtime._resolve_launch_target(
            request.launch_target_id, self.id
        )
        existing = self._find_imported_session(
            runtime, request.thread_id, request.launch_target_id
        )
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="codex thread already imported",
            )
        thread = await self._read_thread(
            runtime,
            request.thread_id,
            request.launch_target_id,
            include_turns=request.import_history,
            launch_env=request.launch_env,
        )
        if thread.ephemeral:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="ephemeral codex threads cannot be imported",
            )
        # A pinned transport supersedes launch_mode (mirrors create_session):
        # the agent's native transport takes the structured path below, any
        # other resolves to the tmux wrapper here. With no pinned transport,
        # launch_mode decides: TMUX_WRAPPER always delegates; AUTO falls
        # through when the structured plugin isn't available; DIRECT runs the
        # structured-resume path below.
        if request.transport is not None:
            use_resume_wrapper = request.transport != self.transport_id
        else:
            use_resume_wrapper = request.launch_mode == LaunchMode.TMUX_WRAPPER or (
                request.launch_mode == LaunchMode.AUTO
                and not self.is_available_for_managed_launch(runtime)
            )
        if use_resume_wrapper:
            fallback = runtime.registry.fallback_for_managed_launch()
            if not isinstance(fallback, TmuxPlugin):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="tmux fallback launch is not available",
                )
            return await fallback.import_thread_via_resume(
                runtime,
                backend=backend,
                thread_id=request.thread_id,
                cwd=_thread_cwd(thread),
                launch_target_id=request.launch_target_id,
                title=_thread_title(thread),
                launch_env=request.launch_env,
            )
        session_id = runtime._generate_session_id(self.id)
        session_dir = runtime._session_dir(session_id)
        raw_log = session_dir / "raw.log"
        structured_log = session_dir / "events.jsonl"
        raw_log.touch(exist_ok=True)
        cwd = _thread_cwd(thread)
        now = datetime.now(UTC)
        session = SessionRecord(
            id=session_id,
            backend=backend,
            source=SessionSource.MANAGED,
            transport=self.transport_id,
            title=_thread_title(thread),
            cwd=cwd,
            launch_target_id=launch_target.id if launch_target else None,
            repo_name=_thread_repo_name(thread),
            branch=_thread_branch(thread),
            status=SessionStatus.STARTING,
            created_at=now,
            updated_at=now,
            last_event_at=now,
            raw_log_path=str(raw_log),
            structured_log_path=str(structured_log),
            transport_state={"thread_id": thread.id},
            permission_mode="default",
            launch_env=request.launch_env,
        )
        runtime.storage.create_session(session)
        # Imported sessions start with no per-session args/config_overrides;
        # the effective lists are just whatever the launch target's yaml
        # specifies (`_effective_*` will fold those in).
        effective_cli_args = self._effective_args(runtime, session.launch_target_id, [])
        effective_config_overrides = self._effective_config_overrides(
            runtime, session.launch_target_id, []
        )
        process_env = runtime._agent_process_env(
            self.id, session.launch_env, session_id=session.id
        )
        try:
            await self._require_adapter().restore_session(
                session.id,
                session.cwd,
                thread.id,
                self.client_factory(
                    runtime,
                    session.launch_target_id,
                    custom_args=effective_cli_args,
                    custom_config_overrides=effective_config_overrides,
                    launch_env=process_env,
                ),
                custom_args=effective_cli_args,
                config_overrides=effective_config_overrides,
                launch_env=process_env,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception(
                "codex import failed",
                extra={
                    "session_id": session.id,
                    "thread_id": thread.id,
                    "launch_target_id": session.launch_target_id,
                },
            )
            runtime.storage.update_session(session.id, status=SessionStatus.ERROR)
            await runtime._record_system_event(
                session.id,
                f"Codex thread import failed: {exc}",
                status=SessionStatus.ERROR,
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"failed to import codex thread: {exc}",
            ) from exc

        async def read_history() -> list[EventRecord]:
            reports = await self._read_subagent_reports(
                runtime,
                subagent_report_sources(thread.turns),
                request.launch_target_id,
                request.launch_env,
            )
            return turns_to_events(thread.turns, session.id, reports)

        await runtime.seed_thread_history(
            session.id, read_history, enabled=request.import_history
        )
        await self._register_rate_limit_probe(runtime, session.id, cwd, launch_target)
        await runtime._record_system_event(
            session.id,
            self.format_import_message(cwd, launch_target),
            status=SessionStatus.IDLE,
            metadata={"imported_thread_id": thread.id},
        )
        return runtime.get_session(session.id)

    async def list_models(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None = None,
        include_hidden: bool = False,
        account_profile_id: str | None = None,
    ) -> dict[str, Any]:
        config = self._config(runtime)
        default_model = config.default_model_id
        default_effort = config.default_effort
        cwd = self.client_cwd(runtime, launch_target_id)
        launch_target = runtime._resolve_launch_target(launch_target_id, self.id)
        env = await runtime.discovery_env(self.id, launch_target, account_profile_id)
        try:
            response = await self._require_adapter().list_models(
                cwd=cwd,
                client_factory_override=self.client_factory(
                    runtime, launch_target_id, launch_env=env
                ),
                include_hidden=include_hidden,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"codex model discovery failed: {exc}",
            ) from exc
        models: list[dict[str, Any]] = []
        for entry in response.data:
            if entry.hidden and not include_hidden:
                continue
            supported_efforts = [
                option.reasoning_effort.value
                for option in (entry.supported_reasoning_efforts or [])
            ]
            models.append(
                {
                    "id": entry.model,
                    "label": entry.display_name or entry.model,
                    "description": entry.description or None,
                    "is_default": entry.is_default,
                    "hidden": entry.hidden,
                    "supported_efforts": supported_efforts,
                    "default_effort": (
                        entry.default_reasoning_effort.value
                        if entry.default_reasoning_effort is not None
                        else None
                    ),
                }
            )
            if default_model is None and entry.is_default:
                default_model = entry.model
        default_model_label: str | None = None
        if default_model:
            for model in models:
                if model.get("id") == default_model:
                    default_model_label = model.get("label")
                    break
        return {
            "backend": self.id,
            "models": models,
            "default_model_id": default_model,
            "default_model_label": default_model_label,
            "default_effort": default_effort,
            "supports_free_text": True,
        }

    async def list_command_completions(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        *,
        trigger: str = "/",
        force_refresh: bool = False,
    ) -> list[CommandCompletion]:
        if trigger == "/":
            return static_slash_completions(self.id, self.capabilities)
        if trigger != "$":
            return []
        try:
            skills = await self._require_adapter().list_skills(
                session.id,
                force_reload=force_refresh,
            )
        except Exception:
            return []
        completions: list[CommandCompletion] = []
        seen: set[str] = set()
        for skill in skills:
            name = skill.get("name")
            if not isinstance(name, str) or not name:
                continue
            command = f"${name}"
            if command in seen:
                continue
            path = skill.get("path")
            if not isinstance(path, str) or not path:
                continue
            description = skill.get("shortDescription") or skill.get("description")
            completions.append(
                CommandCompletion(
                    id=f"{self.id}:skill:{name}",
                    trigger="$",
                    replacement=f"{command} ",
                    name=name,
                    description=description if isinstance(description, str) else None,
                    kind="skill",
                    source="codex_skill",
                    dispatch=CompletionDispatch.STRUCTURED_SKILL,
                    metadata={"path": path},
                )
            )
            seen.add(command)
        return completions


def _deny_approval(_method: str, _params: dict[str, Any] | None) -> dict[str, Any]:
    return {"decision": "decline"}


_PLAN_ITEM_WINDOW = 200


class _CurrentPlan(NamedTuple):
    event: EventRecord
    plan_id: str
    text: str


def _current_plan(runtime: "SessionRuntime", session_id: str) -> _CurrentPlan | None:
    """The plan awaiting a decision: the newest plan item names it, and its text
    is the newest non-empty one among that id's items. ``None`` when the newest
    item has no id, a decision followed it, or an older item of another id is
    reached before any text."""
    current_id: str | None = None
    for event in runtime.storage.events_by_metadata(
        session_id, "item_type", "plan", newest_first=True, limit=_PLAN_ITEM_WINDOW
    ):
        plan_id = _plan_id_for_event(event)
        if not plan_id or (current_id is not None and plan_id != current_id):
            return None
        decided = {
            decision.metadata["plan_item_id"]
            for decision in runtime.storage.events_by_metadata(
                session_id, "plan_decision", after_sequence=event.sequence
            )
            if isinstance(decision.metadata.get("plan_item_id"), str)
            and decision.metadata.get("plan_decision") in PLAN_DECISIONS
        }
        if plan_id in decided:
            return None
        current_id = plan_id
        text = _plan_text_for_event(event)
        if text:
            return _CurrentPlan(event, plan_id, text)
    return None


def _current_plan_text_for_item(
    runtime: "SessionRuntime", session_id: str, plan_item_id: str
) -> str:
    current = _current_plan(runtime, session_id)
    return current.text if current and current.plan_id == plan_item_id else ""


def _plan_id_for_event(event: EventRecord) -> str | None:
    plan = event.metadata.get("plan")
    if isinstance(plan, dict):
        plan_id = plan.get("id")
        if isinstance(plan_id, str) and plan_id:
            return plan_id
    item_id = event.metadata.get("item_id")
    if isinstance(item_id, str) and item_id:
        return item_id
    payload = event.metadata.get("payload")
    if isinstance(payload, dict):
        item = payload.get("item")
        if isinstance(item, dict):
            item_id = item.get("id")
            if isinstance(item_id, str) and item_id:
                return item_id
    return None


def _plan_text_for_event(event: EventRecord) -> str:
    plan = event.metadata.get("plan")
    if isinstance(plan, dict):
        text = plan.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
    payload = event.metadata.get("payload")
    if not isinstance(payload, dict):
        return ""
    item = payload.get("item")
    if not isinstance(item, dict):
        return ""
    text = item.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return ""


def _format_plan_approval_prompt(plan: str, note: str | None = None) -> str:
    lines = [
        "User has approved your plan. You can now start coding. "
        "Start with updating your todo list if applicable.",
        "",
        "## Approved Plan:",
        plan,
    ]
    if note:
        lines.extend(["", "User note:", note])
    return "\n".join(lines)


def _format_plan_rejection_prompt(decision: str, note: str | None) -> str:
    if decision == "cancel":
        intro = "User has cancelled the plan; stay in plan mode and wait for further instructions."
    else:
        intro = (
            "User has declined the plan; stay in plan mode and revise the plan "
            "based on the note below before proposing a new plan."
        )
    lines = [intro]
    if note:
        lines.extend(["", "User note:", note])
    return "\n".join(lines)


def _format_codex_status(session: SessionRecord) -> str:
    lines = [
        "Codex session status",
        f"- Status: {session.status.value}",
        f"- Backend: {session.backend}",
        f"- Transport: {session.transport}",
        f"- CWD: {session.cwd}",
    ]
    if session.launch_target_id:
        lines.append(f"- Launch target: {session.launch_target_id}")
    if session.repo_name:
        repo = session.repo_name
        if session.branch:
            repo = f"{repo} ({session.branch})"
        lines.append(f"- Repo: {repo}")
    if session.model:
        lines.append(f"- Model: {session.model}")
    if session.effort:
        lines.append(f"- Effort: {session.effort}")
    if session.permission_mode:
        lines.append(f"- Permission mode: {session.permission_mode}")
    thread_id = session.transport_state.get("thread_id")
    if isinstance(thread_id, str) and thread_id:
        lines.append(f"- Thread: {thread_id}")
    return "\n".join(lines)


def _thread_cwd(thread: Any) -> str:
    cwd = getattr(thread, "cwd", "")
    return getattr(cwd, "root", cwd)


def _thread_title(thread: Any) -> str:
    if thread.name:
        return thread.name
    preview = (thread.preview or "").strip()
    if preview:
        return preview.splitlines()[0][:80]
    return f"Codex {Path(_thread_cwd(thread)).name or thread.id}"


def _thread_branch(thread: Any) -> str | None:
    git_info = getattr(thread, "git_info", None)
    return git_info.branch if git_info is not None else None


def _thread_repo_name(thread: Any) -> str | None:
    git_info = getattr(thread, "git_info", None)
    if git_info is not None and git_info.origin_url:
        normalized = git_info.origin_url.rstrip("/").removesuffix(".git")
        name = normalized.rsplit("/", 1)[-1]
        if name:
            return name
    return Path(_thread_cwd(thread)).name or None


def build_plugin() -> CodexPlugin:
    return CodexPlugin()


__all__ = [
    "CodexLaunchTargetConfig",
    "CodexPlugin",
    "CodexPluginConfig",
    "build_plugin",
]
