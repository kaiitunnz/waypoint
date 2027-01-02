import asyncio
import base64
import binascii
import fnmatch
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import threading
import uuid
from collections import defaultdict
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    nullcontext,
    suppress,
)
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic
from typing import IO, Any, TextIO, cast

from fastapi import HTTPException, status

from waypoint import fork_notes, session_search
from waypoint.assistant_assets import ensure_assistant_assets
from waypoint.assistant_boot import AssistantBoot
from waypoint.asyncio_tasks import cancel_and_wait
from waypoint.attachments import (
    AttachmentStore,
    ResolvedAttachment,
    append_attachments,
)
from waypoint.backends import BackendRegistry, get_registry
from waypoint.backends.account_profiles import (
    account_profile_static_checks,
    probe_account,
    redacted_profile_metadata,
    resolve_account_profiles,
)
from waypoint.backends.base import (
    AgentLaunchContract,
    BackendPlugin,
    ConfigDirNotReadyError,
    ConfigDirValidating,
    ContextUsageRebasing,
    DefaultConfigDirProviding,
    ForkPlan,
    ForkPoints,
    FreshThreadRestarting,
    InPlaceSwitchBack,
    RestoreLanes,
    ShellCommands,
    ShellOutputUnavailable,
    SwitchBackOutcome,
    config_dir_for,
)
from waypoint.backends.capabilities import BackendCapabilities
from waypoint.backends.completions import static_slash_completions
from waypoint.backends.events import (
    USER_SHELL_SENDER_KEY,
    USER_SHELL_SENDER_TITLE_KEY,
    USER_SHELL_SENT_KEY,
    mark_important,
    posted_files_event,
)
from waypoint.backends.plugin_config import AccountProfileConfig
from waypoint.backends.tmux.adapter import TmuxAdapter, TmuxError
from waypoint.backends.tmux.normalize import (
    TMUX_CONTENT_KINDS,
    NormalizedChunk,
    TerminalNormalizer,
)
from waypoint.backends.transcript_fs import (
    LocalTranscriptFilesystem,
    TranscriptFilesystem,
)
from waypoint.backends.transcript_fs_remote import RemoteTranscriptFilesystem
from waypoint.backends.transcripts import (
    ThreadAvailability,
    TranscriptUnavailableError,
    ensure_symlink_shared,
    ensure_thread_available,
    setup_transcripts_symlink,
    unpersisted_thread_error,
)
from waypoint.builtin_completions import waypoint_builtin_completions
from waypoint.cli_token import cli_environment
from waypoint.context_watch.capabilities import resolve_compaction
from waypoint.context_watch.service import ContextWatchService
from waypoint.credentials import Credentials
from waypoint.events import (
    CLIENT_ID_KEY,
    FORK_ORIGIN_METHOD,
    NOT_DELIVERED_KEY,
    PEER_SENDER_KEY,
    USER_SHELL_REFUSED_KEY,
    USER_SHELL_UNSEEN_KEY,
)
from waypoint.fork_points import refused
from waypoint.fork_summaries import ForkSummaries
from waypoint.git_meta import resolve_git_meta
from waypoint.held import HeldQueue, UnsentMessageKeptError
from waypoint.item_streams import ItemStreams
from waypoint.launch_env import SESSION_ID_ENV_KEY, protected_launch_env_keys
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.manager import ManagerRegistry
from waypoint.notifications import (
    NotificationIntent,
    NotificationService,
    SuppressionReason,
    intent_from_event,
    intent_from_inbox_item,
)
from waypoint.offload import run_cleanup, run_read, run_worktree
from waypoint.pending_asks import PendingAskFeed
from waypoint.pending_questions import PendingQuestionTracker
from waypoint.perf import debug_timer
from waypoint.pictures import run_picture_work
from waypoint.plugin_availability import PluginAvailability
from waypoint.presets import PresetManager
from waypoint.refusals import RefusalError, request_closed
from waypoint.request_once import RequestOnce
from waypoint.restores import RestoreCoordinator
from waypoint.scheduler import Scheduler
from waypoint.schemas import (
    AWAITING_ANSWER_KEY,
    PLUGIN_USAGE_SELECTION,
    AccountProbeResult,
    AssistantSummary,
    AttachmentOrigin,
    AttachmentSpec,
    BoardChannel,
    BoardEntry,
    BoardEntryUpdateRequest,
    BoardPostRequest,
    CommandCompletion,
    EventKind,
    EventRecord,
    EventsPageResponse,
    ForkEnd,
    ForkFromNothing,
    ForkFromSummary,
    ForkOptions,
    ForkStart,
    ForkSummaryOption,
    HeldMessageOrigin,
    InboxAttachmentBlockInput,
    InboxAttachmentRef,
    InboxBlockInput,
    InboxItem,
    InboxListResponse,
    InboxPostRequest,
    InboxReplyInput,
    InboxStatus,
    LaunchMode,
    LaunchSettingsResponse,
    LaunchSettingsUpdateRequest,
    PeerInputRequest,
    ProfileCheck,
    ProfileDoctorReport,
    ProviderUsageSnapshot,
    ProviderUsageStatus,
    ScheduledMessageStatus,
    SessionApprovalRequest,
    SessionAttachRequest,
    SessionCommandInvocation,
    SessionCreateRequest,
    SessionDeriveRequest,
    SessionEnvelope,
    SessionForkRequest,
    SessionHistoryPage,
    SessionInputRequest,
    SessionPlanApprovalRequest,
    SessionRateLimitUsage,
    SessionRecord,
    SessionSource,
    SessionStatus,
    ShellInputRequest,
    TokenUsageInit,
    TokenUsageRecord,
    TransportSettingsOption,
    UsageLimitSource,
    UsageLimitSourceUpdateRequest,
    UsageSelection,
    WakeRegisterRequest,
    WakeSubscription,
)
from waypoint.served_events import ServedEvents
from waypoint.served_inbox import ServedInbox
from waypoint.session_presence import SessionPresenceRegistry
from waypoint.settings import Settings
from waypoint.ssh_master import SshMasterManager, SshMasterStatus
from waypoint.storage import Storage
from waypoint.telemetry.facts import TelemetryFilter, TelemetryRange
from waypoint.telemetry.ingest import TelemetryIngester
from waypoint.telemetry.instance import service as instance_service
from waypoint.telemetry.instance.model import DataQuality as InstanceDataQuality
from waypoint.telemetry.instance.nl import build_instance_nl_aggregate
from waypoint.telemetry.nl import (
    NLGenerationState,
    NLGenerationStatus,
    NLGenerationTrigger,
    NLInsight,
    NLInstanceBullet,
)
from waypoint.telemetry.query import (
    host_tz_name,
    resolve_preset_range,
    subtract_calendar_months,
)
from waypoint.telemetry.summarizer import CodingAgentSummarizer, build_nl_request
from waypoint.tool_pictures import ToolPictures
from waypoint.transports import (
    InputBlockedError,
    RestartRequiredError,
    TransportAdapter,
)
from waypoint.usage_providers import UsageProviderService, profile_default
from waypoint.usage_providers.registry import build_providers
from waypoint.workspace_preview import read_text_prefix
from waypoint.worktrees import (
    Worktree,
    WorktreeError,
    discard_worktree,
    make_worktree,
    remove_worktree,
)

TMUX_TRANSPORT_ID = "tmux"
# Per-request HTTP timeout for usage-provider fetches (NFR2: bounded I/O).
_USAGE_PROVIDER_HTTP_TIMEOUT = 15.0
# How long an event Waypoint adds itself waits for the agent's transcript.
_SETTLE_TRANSCRIPT_TIMEOUT_SECONDS = 2.0
# A killed pane's agent is not waited for, and writes on for a moment.
_AGENT_EXIT_SECONDS = 1.0


@dataclass(frozen=True)
class CloneLaunchSnapshot:
    """A source session's effective launch env and profile label, for ``/new``.

    Runtime-only — no public request field carries it, so an HTTP caller cannot
    supply a launch environment.
    """

    launch_env: dict[str, str]
    account_profile_label: str | None


@dataclass(frozen=True)
class PostedFile:
    """One file of a ``post-files`` command."""

    # The name it was posted under, which is not a path on this host.
    filename: str
    # The type the upload declared.
    content_type: str | None
    # Its bytes.
    content: IO[bytes]


COMPLETION_REFRESH_INTERVAL_SECONDS = 30.0
# Debounce window for streaming-driven session_state / session_list
# broadcasts. A burst of streamed events collapses into one broadcast per
# window instead of one per token; lifecycle changes still broadcast
# immediately, so this only adds at most this much latency to the live
# list/status updates a fast stream produces.
SESSION_BROADCAST_DEBOUNCE_SECONDS = 0.25
# Debounce window for the ``telemetry_update`` WS broadcast. Fact ingestion
# can write in small bursts (a turn boundary derives several facts at once);
# this collapses a burst into one notification per window rather than one
# per fact write.
TELEMETRY_BROADCAST_DEBOUNCE_SECONDS = 1.0
# How often the runtime prunes telemetry facts/rollups past their retention
# windows. Slow cadence — retention is measured in days/months, so a few hours
# of lag is immaterial and keeps this off any hot path.
TELEMETRY_MAINTENANCE_INTERVAL_SECONDS = 6 * 60 * 60
# Default bound on a ``run_oneshot`` turn (CONTRACT-NL.md §2) — long enough for
# a coding agent to read a payload and reply, short enough that a hung one-shot
# doesn't tie up a session/tmux slot indefinitely.
ONE_SHOT_DEFAULT_TIMEOUT_SECONDS = 120.0
# Poll cadence while awaiting one-shot turn completion. Cheap (a single
# in-memory storage read) so a short interval doesn't cost anything real.
ONE_SHOT_POLL_INTERVAL_SECONDS = 0.5
# The per-session structured log (events.jsonl) is a write-only audit/debug
# artifact; the SQLite store is the source of truth for replay. Flushing every
# write turns the streaming path into a syscall per event, so we let the buffer
# absorb a short run and flush once it crosses this many writes (and always on
# close). A crash can lose at most the last few un-flushed lines, all of which
# are still durable in SQLite.
STRUCTURED_LOG_FLUSH_EVERY = 16
# Stable sentinel returned when a launch's working directory does not exist.
# The frontend matches it (like ``ssh-master-required``) to surface an inline
# error on the working-directory field instead of the generic banner.
CWD_NOT_FOUND_DETAIL = "cwd-not-found"
# Content-free line delivered to a woken subscriber. The wake carries no
# authoritative payload — the woken session re-reads the board/inbox itself.
WAKE_INPUT_TEXT = "Board/inbox changed — run your cycle."


log = logging.getLogger("waypoint.runtime")


def local_dir_exists(path: str) -> bool:
    return Path(path).expanduser().is_dir()


def _plugin_env(
    plugin: BackendPlugin,
    launch_env: dict[str, str],
    launch_target: SshLaunchTargetConfig | None = None,
) -> dict[str, str]:
    """The plugin's ``default_env``, then the launch target's ``remote_env``, then
    ``launch_env``, then its required ``extra_env`` over all of them."""
    return {
        **getattr(plugin, "default_env", {}),
        **(launch_target.remote_env if launch_target is not None else {}),
        **launch_env,
        **plugin.extra_env,
    }


def require_existing_local_dir(cwd: str) -> str:
    """Expand ``~`` and return the resolved local cwd, raising 400 if it is not
    an existing directory.

    An unchecked missing cwd is handed to tmux / ``Popen``, which silently fall
    back to ``$HOME``; the agent then runs in the wrong directory and — for the
    tty-tail transport — writes its transcript where the tailer is not watching,
    leaving an empty transcript. Failing fast surfaces the typo instead.
    """
    resolved = str(Path(cwd).expanduser())
    if not local_dir_exists(resolved):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=CWD_NOT_FOUND_DETAIL,
        )
    return resolved


_NON_REPLY_ITEM_KINDS = frozenset({"reasoning", "progress"})


def _attachment_ids(events: list[EventRecord]) -> set[str]:
    return {
        entry["id"]
        for event in events
        if isinstance(listed := event.metadata.get("attachments"), list)
        for entry in listed
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }


def _write_structured_log(path: str, events: list[EventRecord]) -> None:
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.writelines(
            json.dumps(event.model_dump(mode="json")) + "\n" for event in events
        )


def _assemble_agent_reply(events: list[EventRecord]) -> str:
    """Join final-answer deltas by item id in sequence order.

    User and tool events discard earlier narration. Reasoning and progress
    are excluded; distinct answer items are separated by blank lines.
    """
    groups: dict[str, list[str]] = {}
    for event in sorted(events, key=lambda event: event.sequence):
        if event.kind in {
            EventKind.USER_INPUT,
            EventKind.TOOL_CALL,
            EventKind.TOOL_RESULT,
        }:
            groups.clear()
            continue
        if event.kind != EventKind.AGENT_OUTPUT:
            continue
        metadata = event.metadata
        if metadata.get("item_kind") in _NON_REPLY_ITEM_KINDS:
            continue
        item_id = metadata.get("item_id")
        key = (
            item_id
            if isinstance(item_id, str) and item_id
            else f"_solo:{event.sequence}"
        )
        groups.setdefault(key, []).append(event.text)
    parts = ["".join(chunks) for chunks in groups.values()]
    return "\n\n".join(part for part in parts if part.strip())


@dataclass(frozen=True)
class PreparedInput:
    session: SessionRecord
    request: SessionInputRequest
    attachments: list[ResolvedAttachment]


@dataclass
class _StructuredLogHandle:
    """Open append handle for a session's structured log plus its write count
    since the last flush, so the streaming path can batch flushes."""

    handle: TextIO
    pending: int = 0


@dataclass(frozen=True)
class _NLActiveRun:
    """The in-flight NL-digest regeneration: the single-flight authority.

    Held on ``SessionRuntime._nl_active`` while a run is active (``None``
    otherwise). ``range``/``filters`` are the *resolved* query descriptor the run
    targets — a new trigger coalesces when they match and is rejected-with-reason
    when they differ. ``generation_id`` guards the settle so a superseded/deleted
    run's late ``finally`` cannot re-write a stale marker.
    """

    generation_id: str
    range: TelemetryRange
    filters: TelemetryFilter
    requested_at: datetime


SAFE_NAME = re.compile(r"[^a-zA-Z0-9_-]+")
CompletionCacheKey = tuple[str, str]


def _raw_log_end_offset(path: Path) -> int:
    # Returns a text-mode tell() cookie at EOF, matching the offsets
    # _ingest_raw_output records so a later seek() round-trips cleanly.
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            handle.seek(0, os.SEEK_END)
            return handle.tell()
    except OSError:
        return 0


def _read_and_normalize(
    normalizer: TerminalNormalizer,
    session_id: str,
    path: Path,
    offset: int,
    start_sequence: int,
) -> tuple[int, NormalizedChunk | None]:
    with path.open("r", encoding="utf-8", errors="ignore") as handle:
        handle.seek(offset)
        chunk = handle.read()
        new_offset = handle.tell()
    if not chunk.strip():
        return new_offset, None
    return new_offset, normalizer.normalize(session_id, chunk, start_sequence)


class BroadcastHub:
    def __init__(self) -> None:
        self.global_queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self.session_queues: dict[str, set[asyncio.Queue[dict[str, Any]]]] = (
            defaultdict(set)
        )
        # Per-inbox-item streams for ``/ws/inbox/{id}`` (drives ``inbox wait``).
        # A third keyed set alongside the session queues; ``publish`` stays
        # generic — it just fans onto whichever keyed set the caller names.
        self.inbox_queues: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(
            set
        )

    def subscribe_global(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.global_queues.add(queue)
        return queue

    def subscribe_session(self, session_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.session_queues[session_id].add(queue)
        return queue

    def subscribe_inbox(self, item_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.inbox_queues[item_id].add(queue)
        return queue

    def unsubscribe_global(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self.global_queues.discard(queue)

    def unsubscribe_session(
        self, session_id: str, queue: asyncio.Queue[dict[str, Any]]
    ) -> None:
        self.session_queues[session_id].discard(queue)
        if not self.session_queues[session_id]:
            self.session_queues.pop(session_id, None)

    def unsubscribe_inbox(
        self, item_id: str, queue: asyncio.Queue[dict[str, Any]]
    ) -> None:
        self.inbox_queues[item_id].discard(queue)
        if not self.inbox_queues[item_id]:
            self.inbox_queues.pop(item_id, None)

    async def publish(
        self,
        message: SessionEnvelope,
        session_id: str | None = None,
        inbox_id: str | None = None,
    ) -> None:
        payload = message.model_dump(mode="json")
        for queue in list(self.global_queues):
            await queue.put(payload)
        if session_id is not None:
            for queue in list(self.session_queues.get(session_id, set())):
                await queue.put(payload)
        if inbox_id is not None:
            for queue in list(self.inbox_queues.get(inbox_id, set())):
                await queue.put(payload)


def _inline_blob_bytes(entry: dict[str, Any]) -> bytes | None:
    text = entry.get("text")
    if isinstance(text, str):
        return text.encode("utf-8")
    encoded = entry.get("base64")
    if not isinstance(encoded, str):
        return None
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        log.warning(
            "capture_inline_blobs: malformed base64 for %s", entry.get("filename")
        )
        return None


def _capture_origin(raw: Any) -> AttachmentOrigin | None:
    try:
        return AttachmentOrigin(raw) if raw is not None else None
    except ValueError:
        log.warning("capture_origin: unknown origin %r", raw)
        return None


def _encode_history_cursor(key: tuple[str, str]) -> str:
    return f"{key[0]}|{key[1]}"


def _decode_history_cursor(cursor: str | None) -> tuple[str, str] | None:
    if not cursor:
        return None
    last_event_at, separator, session_id = cursor.partition("|")
    if not separator or not last_event_at or not session_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid history cursor",
        )
    return last_event_at, session_id


class SessionRuntime:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        registry: BackendRegistry | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        # Before anything is started, so nothing inherits them.
        self._credentials = Credentials.capture(settings)
        self.attachments = AttachmentStore(settings.attachments_dir)
        self.tmux = TmuxAdapter(
            unset_env=self._credentials.names, set_env=cli_environment(settings)
        )
        self.normalizer = TerminalNormalizer()
        self.broadcast = BroadcastHub()
        self.ssh_targets = {
            target.id: target for target in self.settings.ssh_targets if target.enabled
        }
        # Owns the password-authenticated ControlMaster sockets for
        # ``ssh_auth == "password"`` targets. Key-auth targets never touch it.
        self.ssh_master = SshMasterManager()
        self.monitor_tasks: dict[str, asyncio.Task[None]] = {}
        # Per-session helpers that capture the agent's native thread id once
        # the underlying CLI has materialized it on disk (Codex writes its
        # rollout file only after the first user input). Spawned by the tmux
        # pane wrapper and by the Codex adapter; stored here so terminate can
        # cancel them alongside the pane monitor.
        self._thread_id_watchers: dict[str, asyncio.Task[None]] = {}
        # Periodic rate-limit refreshers. Structured backends start their own
        # per-session probe inside the SDK adapter at create time; tmux-wrapped
        # sessions have no adapter and need this fallback to keep the usage pill
        # live.
        self._rate_limit_watchers: dict[str, asyncio.Task[None]] = {}
        # Per-session context-usage sources for non-structured transports.
        # Started when a session with is_structured=False is created or restored;
        # cancelled on session exit alongside the other per-session tasks.
        self._context_usage_sources: dict[str, asyncio.Task[None]] = {}
        self._oneshot_sweep_task: asyncio.Task[None] | None = None
        self.availability = PluginAvailability(self)
        self.assistant_boot = AssistantBoot(self)
        # Serializes disruptive per-session lifecycle ops (a launch-settings
        # switch is a terminate→restore sequence that must not interleave with
        # another switch/reattach/terminate on the same session).
        self._session_locks: dict[str, asyncio.Lock] = {}
        # Sessions being deleted, until their row is gone.
        self._deleting: set[str] = set()
        # Thumbnails being written, which later requests for one of them await.
        self._thumbnail_jobs: dict[tuple[str, str, int], asyncio.Task[Path | None]] = {}
        # Resolved remote ``$HOME`` (or ``~user``) per (target id, tilde prefix),
        # so ``_apply_account_profile_env`` can expand a ``~``-relative remote
        # config_dir without an SSH round-trip on its own (synchronous) path.
        self._remote_home_cache: dict[tuple[str, str], str] = {}
        self._completion_cache: dict[CompletionCacheKey, list[CommandCompletion]] = {}
        self._completion_cache_updated_at: dict[CompletionCacheKey, float] = {}
        self._completion_refresh_tasks: dict[
            CompletionCacheKey, asyncio.Task[list[CommandCompletion]]
        ] = {}
        # Fire-and-forget verified-account probes (launch, thread-import,
        # reattach, boot-restore). Tracked so a task isn't GC'd mid-flight;
        # discarded on done.
        self._account_probe_tasks: set[asyncio.Task[None]] = set()
        self.file_offsets: dict[str, int] = {}
        # Open append handles for per-session structured logs, kept around
        # so the streaming path doesn't reopen (and re-stat via get_session)
        # the file on every event. Closed on terminate/delete and at stop().
        self._structured_log_handles: dict[str, _StructuredLogHandle] = {}
        # Coalesced session_state / session_list broadcasting. The
        # streaming event path marks sessions dirty and wakes the flusher
        # instead of re-serializing every session per event; the flusher
        # debounces and emits one broadcast per window. See
        # ``_session_broadcast_loop``.
        self._dirty_session_states: set[str] = set()
        self._session_list_dirty = False
        self._broadcast_wake = asyncio.Event()
        # History change signal carried on every session_list_update: bumped by
        # each mutation broadcast (rename, pin, delete, …) so clients holding a
        # paged copy of exited history know to revalidate it. The per-process
        # epoch keeps a restart from replaying a revision a client has cached.
        self._history_epoch = secrets.token_hex(4)
        self._history_mutations = 0
        self._delete_exited_task: asyncio.Task[int] | None = None
        self._delete_exited_stopping = False
        # Set at shutdown, so a purge in a thread stops between batches.
        self._purge_stop = threading.Event()
        self._purge_task: asyncio.Task[None] | None = None
        self._broadcast_flusher: asyncio.Task[None] | None = None
        # Board/inbox wake dispatch and delivery tasks, cancelled on stop.
        self._wake_tasks: set[asyncio.Task[None]] = set()
        # Coalesced ``telemetry_update`` WS broadcast (CONTRACT.md §4). Whatever
        # writes telemetry facts calls ``mark_telemetry_dirty()``; the debounced
        # loop below is the only thing that publishes onto the broadcast hub.
        self._telemetry_dirty = asyncio.Event()
        self._telemetry_broadcast_task: asyncio.Task[None] | None = None
        # Sessions we've already emitted a CREATED lifecycle fact for this
        # process (the fact itself is idempotent in the store; this just avoids
        # re-enqueueing on every subsequent event).
        self._telemetry_created_seen: set[str] = set()
        self._telemetry_maintenance_task: asyncio.Task[None] | None = None
        self._telemetry_backfill_task: asyncio.Task[None] | None = None
        # Instance-health snapshot: a boot bootstrap and a debounced background
        # refresh so a ≥5-minute-old cache is revalidated off the request path.
        self._instance_bootstrap_task: asyncio.Task[None] | None = None
        self._instance_refresh_task: asyncio.Task[None] | None = None
        # NL-digest regeneration is single-flight and detached from the request:
        # ``_nl_active`` is the in-process authority (a plain attribute mutated
        # only on this event loop — an await-free check-and-set, no lock), and
        # ``_nl_generation_task`` is the tracked detached run cancelled in
        # ``stop()``. The persisted status marker is derived state (CONTRACT-NL §5).
        self._nl_active: _NLActiveRun | None = None
        self._nl_generation_task: asyncio.Task[None] | None = None
        # Id of the personal-assistant singleton, populated by
        # ``_ensure_assistant_session`` during ``start``. ``None`` when the
        # assistant is disabled or its bootstrap failed.
        self.assistant_session_id: str | None = None
        # Taken by each reset, attach, terminate and reattach of the assistant,
        # which reads the current thread once it holds it.
        self._assistant_lock = asyncio.Lock()
        self.registry = registry or get_registry()
        # Merges a streamed item's events once the item finishes.
        self.item_streams = ItemStreams(storage, self.registry)
        self.tool_pictures = ToolPictures(
            storage, self.registry, self.attachments, settings
        )
        self.served_events = ServedEvents(storage, self.tool_pictures, self.attachments)
        self.served_inbox = ServedInbox(storage, self.attachments)
        # Generic telemetry fact ingestion (CONTRACT.md §3). ``None`` when
        # telemetry is disabled; otherwise the runtime feeds it from its
        # event/session-update/token-ledger seams and owns its drain + prune.
        # Constructed after ``self.registry`` so it can read a rate-limit
        # snapshot's account through the plugin's ``rate_limit_account``.
        self.telemetry_ingester: TelemetryIngester | None = (
            TelemetryIngester(
                storage, self.registry, on_persisted=self.mark_telemetry_dirty
            )
            if settings.telemetry_enabled
            else None
        )
        self._transports: dict[str, TransportAdapter] = {}
        for plugin in self.registry.all():
            with self.availability.guard(plugin, "transport_view"):
                self._transports[plugin.transport_id] = plugin.transport_view(self)
        for plugin in self.registry.all():
            with self.availability.guard(plugin, "setup"):
                plugin.setup(self)
        self.restores = RestoreCoordinator(
            self, settings.session_restore_timeout_seconds
        )
        self.presets = PresetManager(storage)
        self.managers = ManagerRegistry(storage)
        self.scheduler = Scheduler(self)
        self._sends: RequestOnce[SessionRecord] = RequestOnce()
        self.held = HeldQueue(self)
        self.fork_summaries = ForkSummaries(self)
        # Forks being made, which outlive the requests for them.
        self._forks: set[asyncio.Task[SessionRecord]] = set()
        # The titles of forks whose sessions are not yet made.
        self._fork_titles: set[str] = set()
        self.questions = PendingQuestionTracker(self)
        self.asks = PendingAskFeed(self)
        self.session_presence = SessionPresenceRegistry()
        self.notifications: NotificationService | None = (
            NotificationService(
                settings.notifications,
                storage,
                token_source=self._credentials.get,
                suppression_reason=self._notification_suppression_reason,
            )
            if settings.notifications.enabled
            and settings.notifications.enabled_channels()
            else None
        )
        # Session-independent usage providers. Constructed after
        # ``telemetry_ingester`` so a provider snapshot can be ingested as an
        # account-scoped fact only when telemetry collection is enabled.
        self.usage_providers: UsageProviderService | None = None
        enabled_providers = settings.enabled_usage_providers()
        # Drop durable snapshots for providers no longer configured/enabled.
        configured_ids = {p.id for p in enabled_providers}
        for provider_id in storage.usage_providers.list_provider_ids():
            if provider_id not in configured_ids:
                storage.usage_providers.remove_provider(provider_id)
        if enabled_providers:
            hook = (
                self.telemetry_ingester.ingest_provider_usage
                if self.telemetry_ingester is not None
                else None
            )
            self.usage_providers = UsageProviderService(
                build_providers(
                    settings,
                    storage.usage_providers,
                    _USAGE_PROVIDER_HTTP_TIMEOUT,
                    self._credentials,
                ),
                telemetry_hook=hook,
                observer=self._project_provider_sessions,
            )
        self.context_watch = ContextWatchService(self)

    def transport_for(self, session: SessionRecord) -> TransportAdapter:
        return self._transports[session.transport]

    def require_drivable(self, session_id: str) -> SessionRecord:
        """Refuse an operation that drives the agent while nothing can take it."""
        session = self.get_session(session_id)
        self.availability.require(session)
        self.assistant_boot.require_not_replaced(session_id)
        self.restores.require_restored(session_id)
        return session

    async def start(self) -> None:
        # First, so a requested hold is stored before anything here can deliver
        # or fail.
        self.scheduler.consume_hold_request()
        self._broadcast_flusher = asyncio.create_task(
            self._session_broadcast_loop(), name="session-broadcast-flusher"
        )
        if self.telemetry_ingester is not None:
            await self.telemetry_ingester.start()
            # The broadcast flusher only has a purpose while collection is on;
            # keeping it off when disabled makes the disabled state complete.
            self._telemetry_broadcast_task = asyncio.create_task(
                self._telemetry_broadcast_loop(), name="telemetry-broadcast-flusher"
            )
            # Backfill and pruning run off the boot path so a large history
            # never delays startup or blocks a turn. Historical import is a
            # separate opt-in from live collection.
            if self.settings.telemetry_backfill:
                self._telemetry_backfill_task = asyncio.create_task(
                    self._run_telemetry_backfill(), name="telemetry-backfill"
                )
            # Settle any ``generating`` marker orphaned by a prior process before
            # the maintenance task can start a run and before we serve POSTs (FR-7).
            self._reconcile_nl_status()
            self._telemetry_maintenance_task = asyncio.create_task(
                self._telemetry_maintenance_loop(), name="telemetry-maintenance"
            )
            # Compute an initial current snapshot + (on first enablement or a due
            # tick) a daily history point, off the boot path.
            self._instance_bootstrap_task = asyncio.create_task(
                self._bootstrap_instance_snapshot(
                    self.storage.telemetry.instance_snapshot_generation()
                ),
                name="instance-bootstrap",
            )
        # Before any restore can finish and kick its session's held items.
        self.held.start()
        # Before any restore can relaunch the assistant, so it reads them.
        if self.settings.assistant_backend() is not None:
            self._refresh_assistant_assets()
        for session in self.storage.list_sessions():
            # A one-shot has no state worth resuming; the sweep below reaps it.
            if session.source == SessionSource.TELEMETRY:
                continue
            # ERROR sessions get one passive restore attempt at boot — the
            # plugin's restore_session is responsible for tagging them
            # back to ERROR if reattach fails, which the auto-reconnect
            # loop (or the user's /reattach button) can then retry.
            # EXITED stays skipped: that's a terminal user choice.
            available = await self.availability.reconcile(session)
            if available is None or available.status == SessionStatus.EXITED:
                continue
            session = available
            # A password-auth target has no live ControlMaster at boot, so a
            # restore would block on an unanswerable password prompt. Leave the
            # session in its stored state for the user to reconnect (prompting
            # for the password) and /reattach.
            launch_target = self._find_launch_target(session.launch_target_id)
            if (
                launch_target is not None
                and launch_target.requires_password
                and not self.ssh_master.is_connected_cached(launch_target)
            ):
                continue
            plugin = self.registry.plugin_for(session)
            self.restores.spawn_boot(
                session.id,
                self._restore_session_and_warm_completions(plugin, session),
            )
        # One turn of the loop, so each restore has marked its session before
        # anything else is served.
        await asyncio.sleep(0)
        self._oneshot_sweep_task = asyncio.create_task(
            self._sweep_orphaned_oneshot_sessions(), name="oneshot-sweep"
        )
        if unpurged := self.storage.sessions_to_purge():
            self._purge_task = asyncio.create_task(
                self._purge_deleted_sessions(unpurged), name="purge-deleted"
            )
        # Ahead of the assistant and the scheduler: a launch takes its account
        # profile's usage source from the accounts the providers have loaded.
        if self.usage_providers is not None:
            await self.usage_providers.start()
        self.assistant_boot.start()
        for plugin in self.registry.all():
            # Optional lifecycle hook; not part of the BackendPlugin protocol.
            hook = getattr(plugin, "start_background_tasks", None)
            if callable(hook) and plugin.id not in self.availability.failures:
                asyncio.create_task(
                    hook(self),
                    name=f"plugin-bg-{plugin.id}",
                )
        await self.scheduler.start()
        if self.notifications is not None:
            await self.notifications.start()
        await self.context_watch.start()
        self.item_streams.attach(asyncio.get_running_loop())
        self._reconcile_provider_selections()
        # A crash can pin an attachment ref before its inbox row commits; drop
        # memberships whose item no longer exists.
        try:
            removed = self.attachments.reconcile_inbox_references(
                set(self.storage.all_inbox_item_ids())
            )
            if removed:
                log.info("reconciled %d stale inbox attachment references", removed)
        except Exception:
            log.exception("failed to reconcile inbox attachment references")
        # A crash between pinning a scheduled attachment ref and committing its
        # schedule row leaves a dangling pin; drop refs whose schedule is no
        # longer pending (a resolved schedule releases its own refs).
        try:
            removed = self.attachments.reconcile_schedule_references(
                {
                    r.id
                    for r in self.storage.list_scheduled_messages(
                        [ScheduledMessageStatus.PENDING]
                    )
                }
            )
            if removed:
                log.info("reconciled %d stale schedule attachment references", removed)
        except Exception:
            log.exception("failed to reconcile schedule attachment references")
        try:
            removed = self.attachments.reconcile_held_references(
                self.storage.held_message_ids()
            )
            if removed:
                log.info("reconciled %d stale held attachment references", removed)
        except Exception:
            log.exception("failed to reconcile held attachment references")

    def _reconcile_provider_selections(self) -> None:
        """Mark provider-selected sessions whose provider is no longer enabled as
        unavailable, retaining their last-good projection. Never falls back to
        plugin data. A still-enabled provider re-projects on its first poll."""
        for session in self.storage.list_sessions():
            if session.usage_limit_source != "usage_provider":
                continue
            provider_id = session.usage_provider_id
            still_enabled = (
                self.usage_providers is not None
                and provider_id is not None
                and self.usage_providers.provider_status(provider_id) is not None
            )
            if still_enabled:
                continue
            existing = session.rate_limit_usage
            if existing is not None and existing.origin == "usage_provider":
                self.storage.update_session(
                    session.id,
                    rate_limit_usage=existing.model_copy(
                        update={"stale": True, "unavailable": True}
                    ),
                )

    async def stop(self) -> None:
        self.item_streams.detach()
        # Context watches stop before anything on the way down writes statuses
        # or stops a queue they send through.
        await self.context_watch.stop()
        for fork in self._forks:
            fork.cancel()
        await asyncio.gather(*self._forks, return_exceptions=True)
        await self.fork_summaries.stop()
        # Whatever delivers messages stops first: a cancelled restore hands its
        # session a deliverable status that nothing has restored.
        await self.held.stop()
        await self.scheduler.stop()
        wake_tasks = list(self._wake_tasks)
        self._wake_tasks.clear()
        await cancel_and_wait(*wake_tasks)
        await self.assistant_boot.stop()
        self._purge_stop.set()
        if self._purge_task is not None:
            await self._purge_task
            self._purge_task = None
        if self._oneshot_sweep_task is not None:
            await cancel_and_wait(self._oneshot_sweep_task)
            self._oneshot_sweep_task = None
        if self._delete_exited_task is not None:
            # Let the in-flight deletion finish rather than cancel it halfway
            # through its cleanup; the sweep stops before the next one.
            self._delete_exited_stopping = True
            with suppress(Exception):
                await self._delete_exited_task
            self._delete_exited_task = None
        self.session_presence.clear()
        if self.notifications is not None:
            await self.notifications.stop()
        if self.usage_providers is not None:
            await self.usage_providers.stop()
        if self._telemetry_backfill_task is not None:
            await cancel_and_wait(self._telemetry_backfill_task)
            self._telemetry_backfill_task = None
        if self._telemetry_maintenance_task is not None:
            await cancel_and_wait(self._telemetry_maintenance_task)
            self._telemetry_maintenance_task = None
        await cancel_and_wait(
            *filter(
                None,
                (
                    self._instance_bootstrap_task,
                    self._instance_refresh_task,
                    self._nl_generation_task,
                ),
            )
        )
        self._instance_bootstrap_task = None
        self._instance_refresh_task = None
        self._nl_generation_task = None
        if self.telemetry_ingester is not None:
            await self.telemetry_ingester.stop()
        await cancel_and_wait(*self.monitor_tasks.values())
        self.monitor_tasks.clear()
        await cancel_and_wait(*self._context_usage_sources.values())
        self._context_usage_sources.clear()
        await self.restores.stop()
        completion_tasks = list(self._completion_refresh_tasks.values())
        self._completion_refresh_tasks.clear()
        await cancel_and_wait(*completion_tasks)
        account_probe_tasks = list(self._account_probe_tasks)
        self._account_probe_tasks.clear()
        await cancel_and_wait(*account_probe_tasks)
        if self._broadcast_flusher is not None:
            await cancel_and_wait(self._broadcast_flusher)
            self._broadcast_flusher = None
        if self._telemetry_broadcast_task is not None:
            await cancel_and_wait(self._telemetry_broadcast_task)
            self._telemetry_broadcast_task = None
        for entry in self._structured_log_handles.values():
            with suppress(Exception):
                entry.handle.close()
        self._structured_log_handles.clear()
        for plugin in self.registry.all():
            try:
                await plugin.shutdown(self)
            except Exception:
                log.exception("backend plugin %s failed to shut down", plugin.id)
        await self.ssh_master.disconnect_all(list(self.ssh_targets.values()))
        self.storage.close()

    async def list_history(
        self,
        query: str = "",
        cursor: str | None = None,
        limit: int = 20,
        exclude_sources: Sequence[str] = (),
    ) -> SessionHistoryPage:
        """Page exited, unpinned sessions, newest activity first.

        ``limit=0`` returns only ``total``. Storage reads run in a worker
        thread; search matching runs outside the storage lock under a time
        budget (``SearchBudgetExceeded`` past it).
        """
        after = _decode_history_cursor(cursor)
        parsed = session_search.parse_query(query)
        if not parsed:
            total = await asyncio.to_thread(
                self.storage.count_history_sessions, exclude_sources
            )
            if limit == 0:
                return SessionHistoryPage(sessions=[], has_more=False, total=total)
            sessions, has_more, next_key = await asyncio.to_thread(
                self.storage.list_history_sessions,
                limit=limit,
                cursor=after,
                exclude_sources=exclude_sources,
            )
            return SessionHistoryPage(
                sessions=sessions,
                has_more=has_more,
                cursor=_encode_history_cursor(next_key) if next_key else None,
                total=total,
            )
        return await asyncio.to_thread(
            self._search_history, parsed, after, limit, exclude_sources
        )

    def _search_history(
        self,
        parsed: session_search.ParsedQuery,
        after: tuple[str, str] | None,
        limit: int,
        exclude_sources: Sequence[str],
    ) -> SessionHistoryPage:
        rows = self.storage.history_search_rows(
            session_search.required_columns(parsed), exclude_sources
        )
        deadline = monotonic() + session_search.SEARCH_BUDGET_SECONDS
        matched = [row for row in rows if session_search.matches(row, parsed, deadline)]
        total = len(matched)
        if limit == 0:
            return SessionHistoryPage(sessions=[], has_more=False, total=total)
        if after is not None:
            matched = [
                row for row in matched if (row["last_event_at"], row["id"]) < after
            ]
        page = matched[:limit]
        has_more = len(matched) > limit
        sessions = self.storage.get_sessions_by_ids([row["id"] for row in page])
        return SessionHistoryPage(
            sessions=sessions,
            has_more=has_more,
            cursor=(
                _encode_history_cursor((page[-1]["last_event_at"], page[-1]["id"]))
                if has_more and page
                else None
            ),
            total=total,
        )

    def get_session(self, session_id: str) -> SessionRecord:
        session = self.storage.get_session(session_id)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="session not found"
            )
        return session

    def _mark_session_read(self, session_id: str, at: datetime) -> None:
        """Advance the session's read marker; broadcast only when it flips the
        session from unread to read."""
        if self.storage.mark_session_read(session_id, at):
            self._publish_session_state(session_id)

    def _follow_presence(self, session_id: str, at: datetime) -> None:
        """While a viewer holds presence, new activity counts as seen."""
        if not self.session_presence.is_active(session_id):
            return
        try:
            self.storage.mark_session_read(session_id, at)
        except Exception:
            # The marker is an add-on: its failure must not skip the idle wake or
            # auto-approval that follow an event.
            log.exception("read marker update failed", extra={"session_id": session_id})

    def register_presence(self, session_id: str, viewer_id: str) -> None:
        """A viewer opened or renewed its lease: everything so far counts as seen."""
        session = self.get_session(session_id)
        self.session_presence.touch(session_id, viewer_id)
        self._mark_session_read(session_id, session.last_event_at)

    def release_presence(self, session_id: str, viewer_id: str) -> None:
        """A viewer left: the session was read up to now."""
        session = self.get_session(session_id)
        self.session_presence.release(session_id, viewer_id)
        self._mark_session_read(
            session_id, max(datetime.now(UTC), session.last_event_at)
        )

    def _launched_read(self, session: SessionRecord) -> SessionRecord:
        """Launch notes are not activity: the new session starts read."""
        stored = self.storage.get_session(session.id)
        if stored is None:
            return session
        self._mark_session_read(session.id, stored.last_event_at)
        return self.storage.get_session(session.id) or stored

    @asynccontextmanager
    async def _keep_read(self, session_id: str) -> AsyncIterator[None]:
        """Restore notes are not activity: a read session stays read, an unread
        one stays unread."""
        before = self.storage.get_session(session_id)
        try:
            yield
        finally:
            try:
                after = self.storage.get_session(session_id)
                if before is not None and after is not None and not before.unread:
                    self._mark_session_read(session_id, after.last_event_at)
            except Exception:
                log.exception(
                    "read marker update failed", extra={"session_id": session_id}
                )

    def _validate_supported_transport(self, backend: str, transport: str) -> None:
        """Reject a transport the named agent does not declare support for.

        Shared by every launch entry point (create, schedule, import) so a
        pinned transport is validated identically wherever a session begins.
        """
        supported = self.registry.supported_transports(backend)
        if transport not in supported:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{backend} cannot be driven over transport "
                    f"{transport!r}; supported: {', '.join(supported)}"
                ),
            )

    def _default_launch_env(
        self,
        backend: str,
        launch_target: SshLaunchTargetConfig | None = None,
    ) -> dict[str, str]:
        env = dict(self.settings.plugin_config(backend).env)
        if launch_target is not None:
            env.update(launch_target.plugin_config(backend).env)
        return env

    def _effective_launch_env_for_request(
        self,
        request: Any,
        launch_target: SshLaunchTargetConfig | None,
    ) -> dict[str, str]:
        if "launch_env" in request.model_fields_set:
            return dict(request.launch_env)
        return self._default_launch_env(request.backend, launch_target)

    def _require_account_profile(
        self,
        backend: str,
        account_profile_id: str,
        launch_target: SshLaunchTargetConfig | None,
    ) -> AccountProfileConfig:
        """Resolve a selected profile or raise 400 if the id is unknown."""
        profiles = resolve_account_profiles(self.settings, backend, launch_target)
        profile = profiles.get(account_profile_id)
        if profile is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"unknown account profile {account_profile_id!r} "
                    f"for backend {backend}"
                ),
            )
        return profile

    def _apply_account_profile_env(
        self,
        backend: str,
        launch_env: dict[str, str],
        account_profile_id: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> tuple[dict[str, str], str | None]:
        """Overlay the selected account profile's config-dir env key.

        Profile-owned: when a profile is selected its ``config_dir`` wins for the
        backend's ``config_dir_env_var``, stripping any raw value the request
        supplied for that key (profile-wins, never a 400 on disagreement).
        Returns ``(launch_env, label)`` — the label for stamping — and is a no-op
        returning ``(launch_env, None)`` when no profile is selected. Unknown
        ids, or a backend without a config-dir env var, are rejected with 400.
        """
        if account_profile_id is None:
            return launch_env, None
        profile = self._require_account_profile(
            backend, account_profile_id, launch_target
        )
        config_dir_key = self.registry.get(backend).capabilities.config_dir_env_var
        if config_dir_key is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"backend {backend} does not support account profiles",
            )
        config_dir = profile.config_dir
        # Expand ``~`` for local launches (the config dir is a path on this
        # host) via the stdlib. Env values are injected shell-quoted so a
        # remote shell won't expand ``~`` itself — a remote ``~``-relative
        # config_dir is expanded here from the cached remote home instead
        # (warmed ahead of this call by an async call site; this method stays
        # synchronous and only reads the cache).
        if launch_target is None:
            config_dir = os.path.expanduser(config_dir)
        elif config_dir.startswith("~"):
            resolved = self._expand_remote_config_dir(launch_target, config_dir)
            if resolved is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "could not resolve remote home for expansion; use an "
                        "absolute config_dir or ensure the target is reachable"
                    ),
                )
            config_dir = resolved
        env = dict(launch_env)
        env[config_dir_key] = config_dir
        return env, profile.label

    @staticmethod
    def _split_tilde_config_dir(config_dir: str) -> tuple[str, str]:
        """Split a ``~``-relative path into its tilde prefix and remainder.

        ``"~/.codex-work"`` -> ``("~", "/.codex-work")``; ``"~alice/x"`` ->
        ``("~alice", "/x")``; bare ``"~"`` -> ``("~", "")``. Mirrors how
        ``os.path.expanduser`` scopes the expansion to the first path segment.
        """
        head, sep, tail = config_dir.partition("/")
        return head, (sep + tail if sep else "")

    def _expand_remote_config_dir(
        self, launch_target: SshLaunchTargetConfig, config_dir: str
    ) -> str | None:
        """Expand a ``~``-relative remote ``config_dir`` from the warm cache.

        Returns ``None`` on a cache miss (target unreachable, or
        :meth:`_ensure_remote_home_cached` never called for this tilde prefix)
        rather than raising, so both the raising overlay
        (``_apply_account_profile_env``) and the non-raising doctor check can
        share the same resolution. A non-``~`` ``config_dir`` is returned
        unchanged.
        """
        if not config_dir.startswith("~"):
            return config_dir
        tilde_prefix, remainder = self._split_tilde_config_dir(config_dir)
        resolved_home = self._remote_home_cache.get((launch_target.id, tilde_prefix))
        if not resolved_home:
            return None
        return resolved_home.rstrip("/") + remainder

    async def _ensure_remote_home_cached(
        self, launch_target: SshLaunchTargetConfig, tilde_prefix: str = "~"
    ) -> None:
        """Resolve and cache ``launch_target``'s remote home for ``tilde_prefix``.

        Auth-agnostic: uses ``launch_target.ssh_capture`` (a plain SSH round
        trip that transparently reuses the ControlMaster socket for
        password-auth targets) rather than ``_require_live_master`` /
        ``connect_launch_target``, both of which are password-only and would
        never warm a key-auth target (the ``ssh_auth`` default). Bare ``~``
        resolves via ``$HOME``; a ``~user`` prefix resolves via shell tilde
        expansion for that user. No-op on cache hit; leaves the cache cold
        (for the synchronous 400 in ``_apply_account_profile_env``) when the
        target is unreachable or reports no home.
        """
        cache_key = (launch_target.id, tilde_prefix)
        if cache_key in self._remote_home_cache:
            return
        remote_cmd = "echo $HOME" if tilde_prefix == "~" else f"echo {tilde_prefix}"
        resolved = (await launch_target.ssh_capture(remote_cmd)).strip()
        if resolved:
            self._remote_home_cache[cache_key] = resolved

    async def _warm_remote_home_for_profile(
        self,
        launch_target: SshLaunchTargetConfig | None,
        backend: str,
        profile_id: str | None,
    ) -> None:
        """Warm the remote-home cache for a profile's tilde prefix before the
        synchronous ``_apply_account_profile_env`` read on the same code path.

        No-op locally. Every path that applies a profile env for a remote
        target (switch, create, import, probe) must call this first, or a
        ``~``-relative remote ``config_dir`` hits a cold cache and 400s. Bare
        ``~`` covers a non-``~`` / unknown / unresolvable profile, since the
        cache read is a no-op for an absolute ``config_dir``.
        """
        if launch_target is None:
            return
        tilde_prefix = "~"
        if profile_id is not None:
            candidate = resolve_account_profiles(
                self.settings, backend, launch_target
            ).get(profile_id)
            if candidate is not None and candidate.config_dir.startswith("~"):
                tilde_prefix, _ = self._split_tilde_config_dir(candidate.config_dir)
        await self._ensure_remote_home_cached(launch_target, tilde_prefix)

    def _ensure_profile_config_dir_ready(
        self,
        backend: str,
        transport_caps: BackendCapabilities,
        launch_env: Mapping[str, str],
        account_profile_id: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> None:
        """Reject a local profile whose config dir would strand this launch on an
        interactive first-run prompt (e.g. claude onboarding), before the process
        is spawned or a running session is destructively switched.

        Two independent facts gate the check, kept on the axes that own them: the
        *agent* (``registry.get(backend)`` — profiles are agent-owned) knows how
        to judge readiness (:class:`ConfigDirValidating`); the resolved
        *transport* knows whether an un-ready dir actually hangs — only an
        interactive TUI in a terminal pane (``has_terminal_pane``) does, so a
        headless transport (``claude --print``) is exempt and never rejected.
        Remote dirs can't be stat'd here, so the check is local-only.
        """
        if account_profile_id is None or launch_target is not None:
            return
        if not transport_caps.has_terminal_pane:
            return
        agent = self.registry.get(backend)
        # The config-dir env var is an agent-axis fact — read it off the agent,
        # not the transport (the generic tmux wrapper is agent-agnostic and
        # leaves it unset). ``has_terminal_pane`` above stays on the transport.
        config_dir = config_dir_for(agent.capabilities, launch_env)
        if config_dir is None or not isinstance(agent, ConfigDirValidating):
            return
        try:
            agent.ensure_config_dir_ready(config_dir)
        except ConfigDirNotReadyError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"account profile {account_profile_id!r} is not set up: {exc}",
            ) from exc

    async def _ensure_new_session_profile_transcript_store(
        self,
        backend: str,
        launch_env: Mapping[str, str],
        account_profile_id: str | None,
        launch_target: SshLaunchTargetConfig | None,
    ) -> None:
        """Prepare a ``symlink_shared`` store before a profile-scoped launch.

        A new thread has no prior transcript to transfer, but its first agent
        process will create the native store. Establish the configured symlink
        first so that process writes directly into the shared tree. The guarded
        helper refuses a populated real directory; migrating existing user data
        remains the explicit ``accounts setup-transcripts`` operation.
        """
        if account_profile_id is None:
            return
        profile = self._require_account_profile(
            backend, account_profile_id, launch_target
        )
        if profile.transcript_policy != "symlink_shared":
            return
        caps = self.registry.get(backend).capabilities
        if caps.native_thread_store is None:
            return
        config_dir = config_dir_for(caps, launch_env)
        if config_dir is None:
            return
        fs: TranscriptFilesystem = (
            LocalTranscriptFilesystem()
            if launch_target is None
            else RemoteTranscriptFilesystem(launch_target)
        )
        try:
            await asyncio.to_thread(
                ensure_symlink_shared,
                Path(fs.expanduser(config_dir)) / caps.native_thread_store,
                Path(fs.expanduser(cast(str, profile.shared_transcript_dir))),
                fs=fs,
            )
        except TranscriptUnavailableError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"cannot prepare account profile transcripts: {exc}",
            ) from exc

    def _agent_process_env(
        self,
        backend: str,
        launch_env: dict[str, str],
        *,
        session_id: str | None = None,
        launch_target: SshLaunchTargetConfig | None = None,
    ) -> dict[str, str]:
        plugin = self.registry.get(backend)
        env = _plugin_env(plugin, launch_env, launch_target)
        if session_id:
            # Runtime-owned keys win even if a user-supplied launch env tried
            # to shadow them.
            env[SESSION_ID_ENV_KEY] = session_id
        return env

    def account_lookup_env(
        self,
        backend: str,
        launch_env: dict[str, str],
        *,
        launch_target: SshLaunchTargetConfig | None = None,
    ) -> dict[str, str]:
        """Env for account-scoped *lookups* (rate-limit/thread/model probes).

        The account a probe authenticates as is selected by the config-dir env
        var (``CLAUDE_CONFIG_DIR``/``CODEX_HOME``), which a profile bakes into
        ``launch_env``, so a lookup resolves the same account the session runs
        as. Adds no runtime-only keys (e.g. ``WAYPOINT_SESSION_ID``) — a read
        helper, not a launch helper. Dispatches through the registry — no
        per-backend branching.

        The overlay differs by where the probe runs:

        - **Local** (``launch_target is None``): the probe subprocess gets an
          explicit ``env=`` dict, so fold ``os.environ`` under the plugin's
          ``default_env``, ``launch_env`` and ``extra_env``.
        - **Remote** (SSH target): the command runs through the target's login
          shell, so send the launch's layers (see ``_plugin_env``) without
          ``os.environ``. Folding ``os.environ`` here would splice the local
          ``PATH`` into the remote command and resolve the wrong remote binary.
        """
        plugin = self.registry.get(backend)
        if launch_target is not None:
            return _plugin_env(plugin, launch_env, launch_target)
        return {**os.environ, **_plugin_env(plugin, launch_env)}

    async def discovery_env(
        self,
        backend: str,
        launch_target: SshLaunchTargetConfig | None,
        account_profile_id: str | None,
    ) -> dict[str, str]:
        """Env for session-less discovery (models, threads, import, delete).

        Mirrors the launch overlay for the read side: the backend's default env
        with the selected profile's ``config_dir`` overlaid on the config-dir
        env var, returned as an ``account_lookup_env`` so a probe resolves the
        same account a session would launch under. ``account_profile_id=None``
        yields the process-default store (back-compat). Warms the remote-home
        cache first so a ``~``-relative remote ``config_dir`` doesn't hit a cold
        cache and 400 — remote profile scoping otherwise inherits the
        remote-switching constraints (task #33). Unknown profile, or a backend
        without a config-dir env var, are rejected with 400 via
        ``_apply_account_profile_env``.
        """
        if account_profile_id is not None and launch_target is not None:
            await self._warm_remote_home_for_profile(
                launch_target, backend, account_profile_id
            )
        base = self._default_launch_env(backend, launch_target)
        env, _ = self._apply_account_profile_env(
            backend, base, account_profile_id, launch_target
        )
        return self.account_lookup_env(backend, env, launch_target=launch_target)

    def _profile_launch_env(
        self,
        backend: str,
        profile_id: str,
        launch_target: SshLaunchTargetConfig | None,
    ) -> dict[str, str]:
        """Build the launch env a profile resolves to, outside any session.

        Mirrors the switch path: the backend's default env with the profile's
        ``config_dir`` overlaid on the config-dir env var. Raises 400 for an
        unknown profile or a backend without a config-dir env var.
        """
        env = self._default_launch_env(backend, launch_target)
        env, _ = self._apply_account_profile_env(
            backend, env, profile_id, launch_target
        )
        return env

    async def probe_account_profile(
        self,
        backend: str,
        profile_id: str,
        *,
        launch_target_id: str | None = None,
        cwd: str = ".",
    ) -> AccountProbeResult:
        """Probe the account an account profile authenticates as.

        Resolves the profile's launch env exactly as a switch would and runs the
        account probe against it — the canonical way to read a profile's verified
        ``account_key``/``label`` (e.g. to fill in ``expected_account_key``).
        Raises 400 when the account can't be verified.
        """
        launch_target = self._resolve_launch_target(launch_target_id, backend)
        if launch_target is not None:
            await self._require_live_master(launch_target)
        await self._warm_remote_home_for_profile(launch_target, backend, profile_id)
        env = self._profile_launch_env(backend, profile_id, launch_target)
        result = await probe_account(
            self, backend, env, launch_target=launch_target, cwd=cwd
        )
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"could not verify the account for profile {profile_id!r} "
                    f"on backend {backend}"
                ),
            )
        return result

    def _stamp_verified_account(
        self, session_id: str, probe: AccountProbeResult, probed_at: datetime
    ) -> None:
        """Persist the verified-account triple from a probe result.

        Shared by every population point (switch, launch, thread-import,
        reattach, boot-restore) so the write is always the same three fields.
        """
        self.storage.update_session(
            session_id,
            verified_account_key=probe.account_key,
            verified_account_label=probe.account_label,
            verified_account_probed_at=probed_at,
        )

    def _carry_verified_account(
        self, source: SessionRecord, fork: SessionRecord
    ) -> SessionRecord:
        """A fork runs on its source's launch env, so it signs in as the same account."""
        if source.verified_account_key is None:
            return fork
        return self.storage.update_session(
            fork.id,
            verified_account_key=source.verified_account_key,
            verified_account_label=source.verified_account_label,
            verified_account_probed_at=source.verified_account_probed_at,
        )

    def _schedule_verified_account_probe(
        self,
        session_id: str,
        backend: str,
        env: dict[str, str],
        *,
        launch_target: SshLaunchTargetConfig | None,
        cwd: str,
    ) -> None:
        """Fire-and-forget probe+stamp of ``verified_account_*``.

        ``probe_account`` is a live, uncached HTTP call with up to a 30s
        timeout, so this always runs off the launch/reattach/restore response
        path. Tracked in ``_account_probe_tasks`` so the task isn't GC'd
        mid-flight; discarded on done.
        """
        task = asyncio.create_task(
            self._probe_and_stamp_verified_account(
                session_id, backend, env, launch_target=launch_target, cwd=cwd
            ),
            name=f"verified-account-probe-{session_id}",
        )
        self._account_probe_tasks.add(task)
        task.add_done_callback(self._account_probe_tasks.discard)

    async def _probe_and_stamp_verified_account(
        self,
        session_id: str,
        backend: str,
        env: dict[str, str],
        *,
        launch_target: SshLaunchTargetConfig | None,
        cwd: str,
    ) -> None:
        # Wraps the whole probe+stamp: a raised probe (timeout) or a
        # post-probe storage write (session deleted mid-probe) must never
        # fail the launch/reattach/restore this runs alongside. A ``None``
        # probe result leaves the prior value untouched rather than
        # clobbering good provenance with a transient failure.
        try:
            probe = await probe_account(
                self, backend, env, launch_target=launch_target, cwd=cwd
            )
            if probe is None:
                return
            self._stamp_verified_account(session_id, probe, datetime.now(UTC))
        except Exception:
            log.exception(
                "failed to probe/stamp verified account for session %s", session_id
            )

    async def _drain_account_probe_tasks(self) -> None:
        """Test seam: await any in-flight verified-account probe tasks."""
        tasks = list(self._account_probe_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def account_doctor(
        self,
        *,
        backend: str,
        launch_target_id: str | None = None,
        show_paths: bool = False,
        show_key: bool = False,
    ) -> list[ProfileDoctorReport]:
        """Run the per-profile ``accounts doctor`` checklist for one backend.

        Static checks (config dir, readiness, transcript setup, support) come
        from the shared server-free checklist; a live ``account_matches_expected``
        check is added when the profile declares an ``expected_account_key`` and
        the target is probeable, and a ``usage_provider`` check when it names a
        provider. A profile with any failing check reports
        ``ok=False`` so the CLI can exit non-zero. Account keys stay out of the
        check details unless ``show_key`` is set (phase-1 redaction rules).
        """
        launch_target = self._resolve_launch_target(launch_target_id, backend)
        local = launch_target is None
        probe_blocked = self.remote_probe_blocked(launch_target_id)
        profiles = resolve_account_profiles(self.settings, backend, launch_target)
        reports: list[ProfileDoctorReport] = []
        for profile_id, profile in profiles.items():
            checks = account_profile_static_checks(
                self.settings,
                backend,
                profile_id,
                profile,
                local=local,
                show_paths=show_paths,
            )
            if launch_target is not None:
                checks.append(
                    await self._remote_config_dir_check(
                        launch_target, profile, probe_blocked, show_paths=show_paths
                    )
                )
            checks.append(
                await self._account_matches_check(
                    backend,
                    profile_id,
                    profile,
                    launch_target,
                    probe_blocked,
                    show_key=show_key,
                )
            )
            if profile.usage_provider is not None:
                checks.append(
                    profile_default.default_check(
                        self.usage_providers, profile.usage_provider
                    )
                )
            reports.append(
                ProfileDoctorReport(
                    backend=backend,
                    profile=profile_id,
                    label=profile.label,
                    ok=all(c.ok for c in checks),
                    checks=checks,
                )
            )
        return reports

    async def _remote_config_dir_check(
        self,
        launch_target: SshLaunchTargetConfig,
        profile: AccountProfileConfig,
        probe_blocked: bool,
        *,
        show_paths: bool,
    ) -> ProfileCheck:
        """Best-effort remote existence check for a profile's config dir.

        ``account_profile_static_checks`` skips its filesystem checks entirely
        for a remote target (it has no launch target to reach over SSH); this
        fills the do-not-regress gap by confirming the config dir actually
        resolves and exists on the target, catching a typo'd/never-created
        remote config dir before it surfaces as a launch-time 400 or (worse) a
        silent onboarding hang. The interactive-onboarding readiness verdict
        (``ConfigDirReadinessReporting``) reads local files and has no remote
        implementation yet — a documented follow-up, not covered here.
        """
        name = "remote_config_dir_exists"
        if probe_blocked:
            return ProfileCheck(
                name=name,
                ok=True,
                detail="skipped: launch target needs an SSH master to probe",
            )
        config_dir = profile.config_dir
        if config_dir.startswith("~"):
            tilde_prefix, _ = self._split_tilde_config_dir(config_dir)
            await self._ensure_remote_home_cached(launch_target, tilde_prefix)
        resolved = self._expand_remote_config_dir(launch_target, config_dir)
        if resolved is None:
            return ProfileCheck(
                name=name,
                ok=False,
                detail=(
                    "could not resolve remote home for '~' expansion; "
                    "target may be unreachable"
                ),
            )
        exists = RemoteTranscriptFilesystem(launch_target).exists(resolved)
        shown = resolved if show_paths else "<hidden; pass --show-paths>"
        return ProfileCheck(
            name=name,
            ok=exists,
            detail=f"remote config dir {shown} "
            + ("exists" if exists else "is missing"),
        )

    async def _account_matches_check(
        self,
        backend: str,
        profile_id: str,
        profile: AccountProfileConfig,
        launch_target: SshLaunchTargetConfig | None,
        probe_blocked: bool,
        *,
        show_key: bool,
    ) -> ProfileCheck:
        name = "account_matches_expected"
        if not profile.expected_account_key:
            return ProfileCheck(
                name=name, ok=True, detail="n/a: no expected_account_key set"
            )
        if probe_blocked:
            return ProfileCheck(
                name=name,
                ok=True,
                detail="skipped: launch target needs an SSH master to probe",
            )
        try:
            env = self._profile_launch_env(backend, profile_id, launch_target)
            probe = await probe_account(self, backend, env, launch_target=launch_target)
        except HTTPException as exc:
            return ProfileCheck(name=name, ok=False, detail=str(exc.detail))
        if probe is None:
            return ProfileCheck(name=name, ok=False, detail="could not verify account")
        if probe.account_key != profile.expected_account_key:
            detail = (
                f"authenticates as {probe.account_key!r}, expected "
                f"{profile.expected_account_key!r}"
                if show_key
                else "authenticates as a different account than expected "
                "(pass --show-key for the keys)"
            )
            return ProfileCheck(name=name, ok=False, detail=detail)
        detail = (
            f"matches {profile.expected_account_key!r}"
            if show_key
            else "matches the expected account"
        )
        return ProfileCheck(name=name, ok=True, detail=detail)

    def setup_account_transcripts(
        self,
        backend: str,
        profile_id: str,
        *,
        launch_target_id: str | None = None,
        shared_dir: str | None = None,
        policy: str | None = None,
    ) -> list[str]:
        """Perform the guarded transcript symlink setup for a profile (local only).

        Migrates a populated native store into the shared transcript dir and
        replaces it with a symlink, per the profile's ``symlink_shared`` policy.
        Never runs implicitly during a switch. Raises 400 for a remote target,
        an unsupported policy, a missing shared dir, or a migration conflict.
        """
        launch_target = self._resolve_launch_target(launch_target_id, backend)
        if launch_target is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="remote setup-transcripts is not supported yet",
            )
        profile = self._require_account_profile(backend, profile_id, None)
        effective_policy = policy or profile.transcript_policy
        if effective_policy != "symlink_shared":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"setup-transcripts only applies to the 'symlink_shared' "
                    f"policy, not {effective_policy!r}"
                ),
            )
        effective_shared = shared_dir or profile.shared_transcript_dir
        if not effective_shared:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "symlink_shared requires a shared dir; set "
                    "shared_transcript_dir on the profile or pass --shared-dir"
                ),
            )
        native_store = self.registry.get(backend).capabilities.native_thread_store
        if native_store is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"backend {backend} has no native transcript store",
            )
        store_dir = Path(profile.config_dir).expanduser() / native_store
        try:
            return setup_transcripts_symlink(
                store_dir, Path(effective_shared).expanduser()
            )
        except TranscriptUnavailableError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc

    async def _require_target_sees(
        self, launch_target: SshLaunchTargetConfig, worktree: Worktree
    ) -> None:
        """Refuse a launch on a target that does not share the server's worktree
        or the repository it belongs to.

        A target that cannot be asked is left to the launch to report.
        """
        filesystem = RemoteTranscriptFilesystem(launch_target)
        seen = (
            ("worktree", worktree.path),
            ("repository", worktree.repo_root),
        )
        for what, path in seen:
            if await asyncio.to_thread(filesystem.probe_dir, path) is False:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"launch target {launch_target.id!r} cannot see the {what} "
                        f"{path}: a worktree for an SSH target needs a repository "
                        "and a worktree folder it shares with the server, so make "
                        "the worktree on the target and pass it as --cwd"
                    ),
                )

    @asynccontextmanager
    async def _in_asked_worktree(
        self,
        request: SessionCreateRequest,
        launch_target: SshLaunchTargetConfig | None,
        session_id: str,
    ) -> AsyncIterator[SessionCreateRequest]:
        """``request`` placed in the worktree it asks for, made on this machine.
        The worktree is kept and recorded on the session when its agent started,
        and discarded when the launch fails before that. A request that asks for
        none is passed on."""
        if (spec := request.worktree) is None:
            yield request
            return
        try:
            worktree = await run_worktree(
                make_worktree, spec, self.settings.worktree_dir
            )
        except WorktreeError as exc:
            detail = str(exc)
            if launch_target is not None and exc.about_repository:
                detail += (
                    " (worktrees are made on the server, not on launch target "
                    f"{launch_target.id!r})"
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=detail
            ) from exc
        try:
            if launch_target is not None:
                await self._require_target_sees(launch_target, worktree)
            # Its folder was not there, so a session that records it lost that
            # worktree earlier, and its delete must not remove this one.
            for other_id in self.storage.sessions_recording_worktree(worktree.path):
                self.storage.update_session(other_id, worktree_path=None)
            placed = {"cwd": worktree.path, "worktree_path": worktree.path}
            yield request.model_copy(update={**placed, "worktree": None})
        except BaseException:
            record = self.storage.get_session(session_id)
            if record is not None and record.status is not SessionStatus.ERROR:
                # Its agent started, so the worktree belongs to the session.
                self.storage.update_session(session_id, worktree_path=worktree.path)
            else:
                await run_worktree(discard_worktree, worktree)
            raise

    async def create_session(
        self,
        request: SessionCreateRequest,
        *,
        preset_id: str | None = None,
        preset_name: str | None = None,
        clone_snapshot: CloneLaunchSnapshot | None = None,
        launch_timeout: float | None = None,
        session_id: str | None = None,
    ) -> SessionRecord:
        """Launch a session. ``launch_timeout`` bounds the launch of one without
        a terminal pane, whose half-started record is then marked ``error``. Pass
        ``session_id`` to reach the record of a launch that fails. A worktree the
        request asks for is made once the request has passed every check, and
        discarded if the agent does not start."""
        if request.source_mode != SessionSource.MANAGED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="use attach endpoint for tmux targets",
            )
        # Validate the usage-limit-source selection before spawning anything so a
        # bad selection fails fast rather than after a live process exists.
        usage_selection = self._effective_usage_selection(request)
        session_id = session_id or self._generate_session_id(request.backend)
        launch_target = self._resolve_launch_target(
            request.launch_target_id, request.backend
        )
        await self._require_live_master(launch_target)
        # A clone reuses the source's effective env, so skip the profile-config
        # reads (remote-home warm here, profile-env overlay and transcript store
        # below) that would re-resolve a possibly-edited profile.
        if clone_snapshot is None:
            await self._warm_remote_home_for_profile(
                launch_target, request.backend, request.account_profile_id
            )
        # Local cwd is fed to subprocess.Popen / tmux new-session, neither of
        # which expand `~`. Resolve it before storing/launching. The remote
        # cwd is left verbatim so the remote shell can do its own expansion.
        if launch_target is not None:
            local_cwd = request.cwd or launch_target.default_cwd
        elif request.worktree is not None:
            # The repository, until the worktree is made.
            local_cwd = request.cwd
        else:
            local_cwd = require_existing_local_dir(request.cwd)
        if clone_snapshot is not None:
            effective_env = dict(clone_snapshot.launch_env)
            account_profile_label = clone_snapshot.account_profile_label
        else:
            effective_env = self._effective_launch_env_for_request(
                request, launch_target
            )
            effective_env, account_profile_label = self._apply_account_profile_env(
                request.backend,
                effective_env,
                request.account_profile_id,
                launch_target,
            )
        request = request.model_copy(
            update={
                "cwd": local_cwd,
                "launch_env": effective_env,
            }
        )
        session_dir = self._session_dir(session_id)
        raw_log = session_dir / "raw.log"
        structured_log = session_dir / "events.jsonl"
        permission_mode = (
            self.registry.get(request.backend).validate_permission_mode(
                self._effective_permission_mode(request)
            )
            or "default"
        )
        # Per-request model wins; otherwise fall back to the per-backend
        # default from the plugin's config block. ``None`` means "let the
        # backend pick" — we omit --model / params.model so the underlying
        # CLI uses its own default instead of waypoint forcing one. Same
        # precedence applies to reasoning effort.
        plugin_config = self.settings.plugin_config(request.backend)
        resolved_model = request.model or plugin_config.default_model_id
        resolved_effort = request.effort or plugin_config.default_effort
        plugin = self.registry.get(request.backend)
        if plugin.capabilities.is_fallback_for_managed_launch:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{request.backend} is a managed-launch wrapper and "
                    "cannot be requested as the target backend"
                ),
            )
        # New-session preflight: an agent that can prove the installed CLI
        # won't honor this model/effort combo raises ValueError here. Not
        # consulted for resume / set-model / set-effort — only brand-new
        # sessions. Optional method (see BackendPlugin's docstring), read
        # defensively so agents that don't implement it (or predate it)
        # still launch unimpeded.
        preflight = getattr(plugin, "validate_new_session_selection", None)
        if preflight is not None:
            try:
                await asyncio.to_thread(
                    preflight,
                    self,
                    resolved_model,
                    resolved_effort,
                    request.launch_target_id,
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        launch_mode = request.launch_mode
        # An omitted transport under AUTO launch resolves to the agent's
        # declared default transport, so every spawn path (UI, CLI, spawned
        # subagents, the scheduler) launches over the same default the catalog
        # advertises rather than only the frontend honoring it. An explicit
        # transport or a non-AUTO launch_mode still wins. Remote (SSH) launch
        # targets are excluded: the local tty-tail/tmux transports can't drive a
        # process on another host, so those keep the agent's native structured
        # launch.
        default_transport = (
            getattr(plugin, "default_transport", plugin.transport_id)
            if request.transport is None
            and launch_mode == LaunchMode.AUTO
            and launch_target is None
            else None
        )
        pinned_transport = request.transport or default_transport
        if pinned_transport is not None:
            # A pinned transport selects the driving plugin via the
            # (agent, transport) pair and takes precedence over launch_mode. The
            # transport must be one the agent declares; the resolved plugin owns
            # that transport (the agent's native adapter, the tty-tail driver, or
            # the tmux wrapper).
            self._validate_supported_transport(request.backend, pinned_transport)
            plugin = self.registry.resolve(request.backend, pinned_transport)
            # When the transport came from the default (not an explicit pin) and
            # its driver isn't ready or isn't structured, fall through to the
            # managed-launch wrapper so a spawn the user didn't pin still yields
            # a session — mirroring the legacy launch_mode-derived fallback.
            if default_transport is not None and (
                not plugin.is_available_for_managed_launch(self)
                or not plugin.capabilities.is_structured
            ):
                fallback = self.registry.fallback_for_managed_launch()
                if fallback is not None:
                    plugin = fallback
        elif launch_mode == LaunchMode.TMUX_WRAPPER:
            fallback = self.registry.fallback_for_managed_launch()
            if fallback is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="tmux fallback launch is not available",
                )
            plugin = fallback
        elif launch_mode == LaunchMode.DIRECT:
            if not plugin.capabilities.is_structured:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{request.backend} cannot be launched directly",
                )
            if not plugin.is_available_for_managed_launch(self):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{request.backend} is not available for direct launch",
                )
        # Structured backends launch their own protocol process; if the
        # requested backend reports its adapter isn't ready (e.g. the
        # Claude PreToolUse hook bundle failed to materialise), or if
        # the backend isn't structured at all, fall through to the
        # registry's wrapper plugin (today: tmux) so the user still
        # gets a session.
        elif (
            not plugin.is_available_for_managed_launch(self)
            or not plugin.capabilities.is_structured
        ):
            fallback = self.registry.fallback_for_managed_launch()
            if fallback is not None:
                plugin = fallback
        # ``plugin`` is now the resolved (agent, transport) driver — its caps
        # carry the transport axis (e.g. ``has_terminal_pane``) the guard needs.
        self._ensure_profile_config_dir_ready(
            request.backend,
            plugin.capabilities,
            effective_env,
            request.account_profile_id,
            launch_target,
        )
        if clone_snapshot is None:
            await self._ensure_new_session_profile_transcript_store(
                request.backend,
                effective_env,
                request.account_profile_id,
                launch_target,
            )
        self.availability.require_plugins(plugin.id, request.backend)
        if plugin.capabilities.has_terminal_pane:
            # Cancelling a pane launch midway would orphan its agent.
            launch_timeout = None
        async with self._in_asked_worktree(
            request, launch_target, session_id
        ) as request:
            git_meta = await resolve_git_meta(request.cwd)
            title = (
                request.title
                or f"{request.backend} {Path(request.cwd).name or request.backend}"
            )
            try:
                async with asyncio.timeout(launch_timeout):
                    session = await plugin.create_session(
                        self,
                        request,
                        session_id=session_id,
                        launch_target=launch_target,
                        title=title,
                        raw_log=raw_log,
                        structured_log=structured_log,
                        git_meta=git_meta,
                        permission_mode=permission_mode,
                        resolved_model=resolved_model,
                        resolved_effort=resolved_effort,
                    )
            except (TimeoutError, asyncio.CancelledError):
                if launch_timeout is not None:
                    await self._record_system_event(
                        session_id,
                        "Session launch did not finish",
                        status=SessionStatus.ERROR,
                    )
                raise
        if request.worktree_path is not None:
            session = self.storage.update_session(
                session.id, worktree_path=request.worktree_path
            )
        # Stamp tags generically after the plugin builds the record, so every
        # backend picks them up without a per-plugin launch-site edit.
        if request.tags:
            session = self.storage.update_session(session.id, tags=request.tags)
        # Preset provenance is opaque display metadata — stamped the same generic
        # way as tags so the runtime never inspects the preset spec.
        if preset_id is not None or preset_name is not None:
            session = self.storage.update_session(
                session.id, preset_id=preset_id, preset_name=preset_name
            )
        # Account-profile selection is opaque display/audit metadata; the
        # profile's config-dir is already baked into launch_env above. Stamped
        # generically like preset provenance.
        if request.account_profile_id is not None:
            session = self.storage.update_session(
                session.id,
                account_profile_id=request.account_profile_id,
                account_profile_label=account_profile_label,
            )
            # Fire-and-forget verified-account probe+stamp — a no-profile
            # launch leaves verified_account_* None.
            self._schedule_verified_account_probe(
                session.id,
                request.backend,
                effective_env,
                launch_target=launch_target,
                cwd=session.cwd,
            )
        session = await self._apply_usage_selection(session, usage_selection)
        self._warm_command_completions(session)
        self._start_context_usage_source(session)
        return self._launched_read(session)

    def _profile_usage_provider(
        self,
        backend: str,
        account_profile_id: str | None,
        launch_target_id: str | None,
    ) -> str | None:
        if account_profile_id is None:
            return None
        profile = resolve_account_profiles(
            self.settings, backend, self._find_launch_target(launch_target_id)
        ).get(account_profile_id)
        return None if profile is None else profile.usage_provider

    def _profile_usage_default(
        self,
        backend: str,
        account_profile_id: str | None,
        launch_target_id: str | None,
    ) -> UsageSelection | None:
        """The usage source a new session on an account profile starts on."""
        return profile_default.default_selection(
            self.usage_providers,
            self._profile_usage_provider(backend, account_profile_id, launch_target_id),
        )

    async def _apply_usage_selection(
        self, session: SessionRecord, selection: UsageSelection
    ) -> SessionRecord:
        """Stamp a validated selection on a just-created session.

        Plugins never read the selection, so it is stamped after launch. A
        provider selection projects its cached snapshot without an upstream
        request.
        """
        if selection.source != "usage_provider":
            return session
        # Clear any plugin-origin projection a launch-time probe wrote before the
        # stamp, in the same write, so it never shows as provider data.
        self.storage.update_session(session.id, **selection.stamp())
        if selection.provider_id is not None:
            await self._project_cached_provider_usage(selection.provider_id, session.id)
        return self.get_session(session.id)

    async def _project_cached_provider_usage(
        self, provider_id: str, session_id: str
    ) -> None:
        """Project the cached snapshot onto ``session_id``, which has just selected
        the provider. The refresh observer keeps its other sessions current."""
        if self.usage_providers is None:
            return
        provider_status = self.usage_providers.provider_status(provider_id)
        if provider_status is not None:
            await self._project_provider_session(
                provider_id,
                session_id,
                self.usage_providers.provider_buckets(provider_id),
                provider_status,
            )

    @staticmethod
    def _same_agent_account(
        record: SessionRecord,
        backend: str,
        launch_target_id: str | None,
        account_profile_id: str | None,
    ) -> bool:
        """Whether ``record`` runs as the given agent account.

        A provider account reports one agent account's usage, so a selection
        carries only to a session on the same backend, launch target, and
        account profile.
        """
        return (
            record.backend,
            record.launch_target_id,
            record.account_profile_id,
        ) == (backend, launch_target_id, account_profile_id)

    def _effective_usage_selection(
        self, request: SessionCreateRequest
    ) -> UsageSelection:
        """Resolve and validate the usage selection for a launch.

        An explicit selection (from the request or its preset) wins; otherwise a
        child on the same agent account as its spawner inherits its selection,
        and any other launch takes its account profile's default.
        """
        if (choice := request.usage_choice) is not None:
            return self.validate_usage_limit_selection(*choice)
        spawner = (
            self.storage.get_session(request.spawner_session_id)
            if request.spawner_session_id
            else None
        )
        if spawner is not None and self._same_agent_account(
            spawner,
            request.backend,
            request.launch_target_id,
            request.account_profile_id,
        ):
            try:
                return self.validate_usage_limit_selection(*UsageSelection.of(spawner))
            except HTTPException as exc:
                # Inheritance is implicit, so an unavailable selection must not
                # fail an unattended spawn.
                log.warning(
                    "spawned child not inheriting unavailable usage source",
                    extra={"spawner_session_id": spawner.id, "detail": exc.detail},
                )
        return (
            self._profile_usage_default(
                request.backend, request.account_profile_id, request.launch_target_id
            )
            or PLUGIN_USAGE_SELECTION
        )

    def _validate_inherited_usage_selection(
        self, source: SessionRecord, action: str
    ) -> UsageSelection:
        """Validate the selection a session derived from ``source`` inherits.

        An unavailable selection fails with an error naming ``source`` and the
        fix.
        """
        try:
            return self.validate_usage_limit_selection(*UsageSelection.of(source))
        except HTTPException as exc:
            subject, settings = (
                ("the assistant", "the assistant's settings")
                if self.is_assistant_session(source)
                else (f"session {source.id}", "the session settings")
            )
            raise HTTPException(
                status_code=exc.status_code,
                detail=(
                    f"cannot {action} {subject}: its usage limit source is "
                    f"unavailable ({exc.detail}); change it in {settings} first"
                ),
            ) from exc

    def _effective_permission_mode(self, request: SessionCreateRequest) -> str | None:
        """Resolve the permission mode to validate for a new session.

        An explicitly requested mode always wins (and may widen). Otherwise a
        child inherits its spawner's mode when they share a backend — modes are
        not portable across backends, so a cross-backend spawn falls back to the
        default rather than copying an invalid value.
        """
        if request.permission_mode is not None:
            return request.permission_mode
        if request.spawner_session_id:
            spawner = self.storage.get_session(request.spawner_session_id)
            if spawner is not None and spawner.backend == request.backend:
                return spawner.permission_mode
        return None

    def _assistant_rows(self) -> list[SessionRecord]:
        return [
            session
            for session in self.storage.list_sessions()
            if session.source == SessionSource.ASSISTANT
        ]

    def _assistant_is_reusable(self, session: SessionRecord) -> bool:
        """Whether boot keeps ``session`` as the assistant."""
        if (
            session.cwd != str(self._assistant_workspace_dir())
            or session.status == SessionStatus.EXITED
        ):
            return False
        if session.status != SessionStatus.ERROR:
            return True
        # An errored pane session cannot relaunch, so it is replaced.
        driver = self.availability.driver(session)
        return driver is None or not driver.capabilities.has_terminal_pane

    async def _ensure_assistant_session(self) -> None:
        """Create / reuse / replace the personal-assistant singleton.

        Reuses the assistant living in the managed workspace unless it exited,
        or it errored in a terminal pane. Otherwise creates a fresh assistant
        and demotes the old rows to ``MANAGED`` (preserving their transcripts as
        ordinary sessions — never destructive); a failed launch leaves them as
        they were. When the assistant is disabled, all assistant rows are
        released back to ``MANAGED`` and no singleton is tracked.
        """
        target_backend = self.settings.assistant_backend()
        existing = self._assistant_rows()
        if target_backend is None:
            for session in existing:
                self.storage.update_session(
                    session.id, source=SessionSource.MANAGED, pinned_at=None
                )
            self.assistant_session_id = None
            return
        # A failed refresh keeps a healthy live assistant tracked, so that asset
        # validation gates only a new thread.
        asset_error = self._refresh_assistant_assets()
        # Reuse any assistant that already lives in the managed workspace,
        # regardless of its backend: the thread is the source of truth, so a
        # backend switched from the UI survives a redeploy. ``assistant_backend()``
        # only seeds the first-ever creation below; later YAML edits to
        # ``assistant.backend`` are ignored while a thread exists (clear context
        # to re-seed). The cwd clause migrates assistants created by older builds
        # (different cwd, bootstrap instructions sent as a visible message) to a fresh,
        # silently-chartered thread.
        live = next(filter(self._assistant_is_reusable, existing), None)
        if live is not None:
            self.assistant_session_id = live.id
            for session in existing:
                if session.id != live.id:
                    self.storage.update_session(
                        session.id, source=SessionSource.MANAGED, pinned_at=None
                    )
            return
        if asset_error is not None:
            raise asset_error
        assistant = self.settings.assistant
        assert assistant is not None  # guarded by target_backend is not None
        with self.assistant_boot.launch():
            created = await self._create_assistant_session(
                target_backend,
                model=assistant.model,
                effort=assistant.effort,
                permission_mode=assistant.permission_mode,
                transport=assistant.transport,
                account_profile_id=assistant.account_profile_id,
            )
        self.assistant_session_id = created.id
        for session in existing:
            self.storage.update_session(
                session.id, source=SessionSource.MANAGED, pinned_at=None
            )

    async def _create_assistant_session(
        self,
        backend: str,
        *,
        model: str | None,
        effort: str | None,
        permission_mode: str | None,
        transport: str | None,
        account_profile_id: str | None = None,
        usage_selection: UsageSelection | None = None,
    ) -> SessionRecord:
        plugin = self.registry.get(backend)
        validated_mode = (
            plugin.validate_permission_mode(permission_mode)
            if permission_mode
            else None
        )
        workspace = self._prepare_assistant_workspace()
        request = SessionCreateRequest(
            backend=backend,
            cwd=workspace,
            title="Personal Assistant",
            model=model,
            effort=effort,
            permission_mode=validated_mode,
            transport=transport,
            account_profile_id=account_profile_id,
            **(usage_selection.as_fields() if usage_selection else {}),
        )
        session_id = self._generate_session_id(backend)
        try:
            # Bounded, as later lifecycle calls wait behind it.
            session = await self.create_session(
                request,
                launch_timeout=self.settings.session_restore_timeout_seconds,
                session_id=session_id,
            )
            return self.storage.update_session(
                session.id,
                source=SessionSource.ASSISTANT,
                pinned_at=datetime.now(UTC),
            )
        except asyncio.CancelledError:
            # A shutdown cannot wait: it gives the tear-down its own grace.
            self.restores.begin_tear_down(
                session_id, partial(self._discard_launch, session_id)
            )
            raise
        except BaseException:
            # A tear-down that fails is logged, and the launch's error stands.
            with suppress(Exception):
                await self.restores.tear_down_within_timeout(
                    session_id, partial(self._discard_launch, session_id)
                )
            raise

    def _assistant_workspace_dir(self) -> Path:
        return self.settings.data_dir / "assistant"

    def _prepare_assistant_workspace(self) -> str:
        """Ensure the assistant's working dir and repo-tracked assets exist.

        The bootstrap files and skills are linked from the repo by default so
        updates are cheap and visible to backends that reload project context.
        The directory is a scratch cwd; shell access reaches the whole host.
        """
        workspace = self._assistant_workspace_dir()
        ensure_assistant_assets(workspace, config_path=self.settings.config_path)
        return str(workspace)

    def _refresh_assistant_assets(self) -> Exception | None:
        """Link the current assets into the assistant's workspace on every boot,
        so a live thread sees repo updates, and return any failure."""
        try:
            self._prepare_assistant_workspace()
        except Exception as exc:
            log.warning("failed to refresh assistant workspace assets", exc_info=True)
            return exc
        return None

    def is_assistant_session(self, session: SessionRecord) -> bool:
        return session.source == SessionSource.ASSISTANT

    # ── generic one-shot managed sessions (telemetry NL, CONTRACT-NL.md §2) ──

    def _telemetry_oneshot_workspace_dir(self) -> Path:
        return self.settings.data_dir / "telemetry_oneshot"

    def _oneshot_payload_path(self, session: SessionRecord) -> Path:
        # Filename is session-scoped (not just the shared workspace dir) so
        # two one-shots in flight at once (a weekly digest tick racing an
        # on-demand generate) can't clobber each other's payload file.
        return (
            self._telemetry_oneshot_workspace_dir()
            / f"telemetry_payload_{session.id}.json"
        )

    async def run_oneshot(
        self,
        *,
        backend: str,
        transport: str | None,
        model: str | None,
        account_profile: str | None,
        instruction: str,
        payload: str,
        permission_mode: str | None = None,
        timeout_s: float = ONE_SHOT_DEFAULT_TIMEOUT_SECONDS,
    ) -> str | None:
        """Run one prompt through a throwaway managed session and return the reply.

        Generic across backends — dispatches through the normal
        ``create_session``/``handle_input`` launch path exactly like every
        other runtime entry point, so there is no per-backend branch here.
        The session is created under the dedicated ``SessionSource.TELEMETRY``
        (excluded from the session list the same way the assistant is),
        relabeled after creation exactly like ``_create_assistant_session``
        does. Config-dir/account-profile handling comes for free from that
        normal launch path — the reason a managed session (``claude_tty`` by
        default) is preferred over a raw ``claude -p`` subprocess.

        ``permission_mode`` passes through to the launched session unchanged
        (``None`` lets the backend pick its own default) — the summarizer
        resolves it from a configured preset when one is set.

        ``instruction`` is a short natural-language contract (rules + the
        expected reply shape); ``payload`` is the (potentially large,
        multi-KB) data to act on. How they're delivered is dispatched on the
        *resolved* (agent, transport) pair's ``has_terminal_pane`` capability
        — never a backend-id check, so any plugin/transport/preset works:

        - Pane-injected transports (``has_terminal_pane`` — claude_tty,
          tmux) drive input via ``tmux send-keys``, which has a practical
          command-length limit a multi-KB payload blows past ("command too
          long"). ``payload`` is written to a file in the one-shot's
          workspace instead, and the submitted prompt is just ``instruction``
          plus a pointer at that filename — the agent reads it with a tool
          call. Auto-approved generically for any ``TELEMETRY``-source
          session (see ``_maybe_auto_approve``) so that Read is never left
          hanging with no one to click approve.
        - Programmatic-input transports (claude_code structured, codex,
          opencode) submit ``instruction`` + ``payload`` together as the
          prompt — no tool call needed, so no approval risk either.

        Awaits turn completion (status settles to idle/waiting-input, or
        exited/error on failure) up to ``timeout_s``, then reads back the
        assembled ``agent_output`` text. Always torn down (terminate +
        delete, payload file included) in a ``finally``. Never raises — any
        failure, including a timeout, returns ``None``.
        """
        session: SessionRecord | None = None
        payload_path: Path | None = None
        try:
            workspace = self._telemetry_oneshot_workspace_dir()
            workspace.mkdir(parents=True, exist_ok=True)
            request = SessionCreateRequest(
                backend=backend,
                cwd=str(workspace),
                title="Telemetry insight (one-shot)",
                model=model,
                transport=transport,
                account_profile_id=account_profile,
                permission_mode=permission_mode,
            )
            session = await self.create_session(request)
            session = self.storage.update_session(
                session.id, source=SessionSource.TELEMETRY, pinned_at=datetime.now(UTC)
            )
            resolved_plugin = self.registry.plugin_for(session)
            if resolved_plugin.capabilities.has_terminal_pane:
                payload_path = self._oneshot_payload_path(session)
                payload_path.write_text(payload, encoding="utf-8")
                delivered_prompt = (
                    f"{instruction}\n\n"
                    f"The data described above is saved as JSON in the file "
                    f"`{payload_path.name}` in your current working directory. "
                    "Read that file and produce your answer following the "
                    "instructions above exactly."
                )
            else:
                delivered_prompt = f"{instruction}\n\n{payload}"
            await self.handle_input(
                session.id, SessionInputRequest(text=delivered_prompt, submit=True)
            )
            settled = await self._await_oneshot_turn(session.id, timeout_s)
            if not settled:
                return None
            events = self.storage.list_events(session.id)
            reply = _assemble_agent_reply(events)
            return reply or None
        except Exception:
            log.warning("telemetry one-shot failed", exc_info=True)
            return None
        finally:
            if payload_path is not None:
                with suppress(OSError):
                    payload_path.unlink(missing_ok=True)
            if session is not None:
                await self._teardown_oneshot_session(session.id)

    async def _await_oneshot_turn(self, session_id: str, timeout_s: float) -> bool:
        """Poll until ``session_id`` settles, returning whether it settled cleanly.

        "Settled" means status reached idle/waiting-input (the turn
        finalized) or exited/error (the backend failed/crashed) — the one
        await-turn-completion primitive a generic one-shot needs and that
        nothing in the runtime provided before (plan §2.9 review B1).
        """
        deadline = monotonic() + timeout_s
        settled_failed = {SessionStatus.EXITED, SessionStatus.ERROR}
        while True:
            session = self.storage.get_session(session_id)
            if session is None:
                return False
            if session.status in settled_failed:
                return False
            if session.status == SessionStatus.IDLE:
                return True
            # WAITING_INPUT is the finished-turn state, but it is *also* the
            # mid-turn state while an approval is pending — the file hand-off
            # path (claude_tty) parks here waiting for the payload-file Read to
            # be approved. Treat it as done only once no approval is
            # outstanding, else the poll can return before the reply exists.
            if (
                session.status == SessionStatus.WAITING_INPUT
                and not self._oneshot_awaiting_approval(session)
            ):
                return True
            if monotonic() >= deadline:
                return False
            await asyncio.sleep(ONE_SHOT_POLL_INTERVAL_SECONDS)

    def _oneshot_awaiting_approval(self, session: SessionRecord) -> bool:
        try:
            return self.transport_for(session).has_pending_approval(session)
        except Exception:
            return False

    async def _teardown_oneshot_session(self, session_id: str) -> None:
        with suppress(Exception):
            await self.terminate(session_id)
        with suppress(Exception):
            await self.delete(session_id, force=True)

    async def _sweep_orphaned_oneshot_sessions(self) -> None:
        """Boot-time reap of any stray ``TELEMETRY`` one-shot session.

        A one-shot's lifetime is seconds; anything still tagged ``TELEMETRY``
        at boot means the process died mid-flight (crash, forced restart)
        before its own ``finally`` teardown ran. Unlike a pending
        side-question there is no durable state worth resuming, so it is
        simply deleted (mirrors the recovery *intent* of
        ``recover_pending_side_questions`` — reap what a restart orphaned —
        without any per-backend mechanism).
        """
        for session in self.storage.list_sessions():
            if session.source == SessionSource.TELEMETRY:
                await self._teardown_oneshot_session(session.id)

    def assistant_summary(self) -> AssistantSummary | None:
        session_id = self.assistant_session_id
        if session_id is None:
            return None
        session = self.storage.get_session(session_id)
        if session is None:
            return None
        plugin = self.availability.driver(session)
        return AssistantSummary(
            session_id=session.id,
            backend=session.backend,
            transport=session.transport,
            native_thread_id=plugin.native_thread_id(session) if plugin else None,
            account_profile_id=session.account_profile_id,
            account_profile_label=session.account_profile_label,
            status=session.status,
            supports_reattach=bool(
                plugin and plugin.capabilities.supports_reattach_after_exit
            ),
        )

    def _require_assistant_summary(self) -> AssistantSummary:
        summary = self.assistant_summary()
        if summary is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="the assistant is disabled",
            )
        return summary

    async def reset_assistant(
        self,
        *,
        backend: str | None = None,
        transport: str | None = None,
        account_profile_id: str | None = None,
        account_profile_supplied: bool = False,
        model: str | None = None,
        effort: str | None = None,
        permission_mode: str | None = None,
        usage: UsageSelection | None = None,
    ) -> AssistantSummary:
        """Rebuild the assistant on a fresh thread (clear context / switch backend).

        Clearing context keeps the *current* thread's backend and live config
        (model / effort / permission mode / transport / account profile), so a context wipe
        doesn't silently revert tuning done from the UI; only an explicit
        ``backend`` switch overrides them, since model/effort/transport are
        backend-specific. waypoint.yaml only seeds the first creation, when no
        live thread exists.

        The previous thread is demoted to an ordinary stopped session so its
        transcript survives in the normal session list — it is never deleted.
        Because boot reuses whatever thread is live, the chosen backend persists
        across redeploys.
        """
        target_backend = self.settings.assistant_backend()
        if target_backend is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="the assistant is disabled",
            )
        async with self._assistant_lock:
            old_id = self.assistant_session_id
            old = self.storage.get_session(old_id) if old_id is not None else None
            chosen = backend or (old.backend if old is not None else target_backend)
            if not self.registry.has_backend(chosen):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"unknown backend: {chosen}",
                )
            # Inherit the live thread's config when staying on the same backend;
            # an explicit request value always wins. A backend switch starts from
            # that backend's defaults because model/effort/transport don't transfer.
            if old is not None and chosen == old.backend:
                model = model if model is not None else old.model
                effort = effort if effort is not None else old.effort
                permission_mode = (
                    permission_mode
                    if permission_mode is not None
                    else old.permission_mode
                )
                transport = transport if transport is not None else old.transport
            if account_profile_supplied:
                selected_profile_id = account_profile_id
            elif old is not None and chosen == old.backend:
                selected_profile_id = old.account_profile_id
            else:
                selected_profile_id = None
            # None leaves the launch to apply the profile's default.
            if (
                usage is None
                and old is not None
                and self._same_agent_account(old, chosen, None, selected_profile_id)
            ):
                usage = self._validate_inherited_usage_selection(
                    old, "start a new thread from"
                )
            # Spawn the replacement before touching the current thread so a failed
            # launch (e.g. a misconfigured backend) leaves the live, pinned
            # assistant intact rather than orphaning the pointer at a stopped row.
            # Reset is the way out of a restore that never ends, so it does not wait
            # for the boot setup.
            try:
                async with self.assistant_boot.replacing():
                    created = await self._create_assistant_session(
                        chosen,
                        model=model,
                        effort=effort,
                        permission_mode=permission_mode,
                        transport=transport,
                        account_profile_id=selected_profile_id,
                        usage_selection=usage,
                    )
            except TimeoutError as exc:
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail="the new assistant thread did not start in time",
                ) from exc
            self.assistant_session_id = created.id
            retired = self._demote_previous_assistant(old, created.id)
            summary = self._require_assistant_summary()
        await self._stop_retired_assistant(retired)
        return summary

    async def import_thread(
        self,
        backend: str,
        body: dict[str, Any],
        usage: UsageSelection | None = None,
    ) -> SessionRecord:
        """Import a backend-side thread as a session, honoring a pinned transport.

        Mirrors ``create_session``: the agent id selects the importing plugin
        and is persisted as the session's ``backend``, while a pinned transport
        selects the plugin that drives the resulting session. The agent owns
        thread-metadata lookup, so the tmux wrapper — which cannot enumerate
        threads — is driven through the agent plugin's resume-via-tmux
        delegation rather than called directly. ``transport=None`` preserves the
        ``launch_mode``-derived path exactly.
        """
        if not self.registry.has_backend(backend):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown backend: {backend}",
            )
        agent_plugin = self.registry.get(backend)
        if agent_plugin.capabilities.is_fallback_for_managed_launch:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{backend} is a managed-launch wrapper and "
                    "cannot be requested as the target backend"
                ),
            )
        schema = agent_plugin.import_request_schema
        if not agent_plugin.capabilities.supports_thread_import or schema is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"thread import is not supported for {backend}",
            )
        request = schema.model_validate(body)
        launch_target_id = getattr(request, "launch_target_id", None)
        launch_target = self._resolve_launch_target(launch_target_id, backend)
        launch_env = (
            dict(cast(Any, request).launch_env)
            if "launch_env" in request.model_fields_set
            else self._default_launch_env(backend, launch_target)
        )
        account_profile_id = getattr(request, "account_profile_id", None)
        await self._warm_remote_home_for_profile(
            launch_target, backend, account_profile_id
        )
        launch_env, account_profile_label = self._apply_account_profile_env(
            backend, launch_env, account_profile_id, launch_target
        )
        request = request.model_copy(update={"launch_env": launch_env})
        transport = getattr(request, "transport", None)
        if transport is not None:
            self._validate_supported_transport(backend, transport)
            # ``runner`` is what the session will run on. A wrapper transport
            # can't enumerate threads, so the agent plugin is then the import
            # *mechanism*.
            runner = self.registry.resolve(backend, transport)
            driver = (
                runner if runner.capabilities.supports_thread_import else agent_plugin
            )
        else:
            driver = agent_plugin
            # No pinned transport: import resumes over the agent's structured
            # (headless) path unless it falls through to the tmux wrapper — the
            # caller forced it, or AUTO can't use the structured adapter. Mirror
            # the plugin's own resume-wrapper predicate so the guards see the
            # transport the session will actually run on.
            launch_mode = getattr(request, "launch_mode", None)
            uses_wrapper = launch_mode == LaunchMode.TMUX_WRAPPER or (
                launch_mode == LaunchMode.AUTO
                and not agent_plugin.is_available_for_managed_launch(self)
            )
            fallback = (
                self.registry.fallback_for_managed_launch() if uses_wrapper else None
            )
            runner = fallback or agent_plugin
        self.availability.require_plugins(backend, runner.id, driver.id)
        self._ensure_profile_config_dir_ready(
            backend, runner.capabilities, launch_env, account_profile_id, launch_target
        )
        if usage is not None:
            usage = self.validate_usage_limit_selection(*usage)
        session = await driver.import_thread(self, request, agent=backend)
        # Persist the profile used for listing/import so a later
        # resume/delete/history-read uses the same state root.
        if account_profile_id is not None:
            session = self.storage.update_session(
                session.id,
                account_profile_id=account_profile_id,
                account_profile_label=account_profile_label,
            )
            # Fire-and-forget verified-account probe+stamp, parity with
            # ``create_session``.
            self._schedule_verified_account_probe(
                session.id,
                backend,
                launch_env,
                launch_target=launch_target,
                cwd=session.cwd,
            )
        usage = usage or self._profile_usage_default(
            backend, account_profile_id, launch_target_id
        )
        if usage is not None:
            session = await self._apply_usage_selection(session, usage)
        return self._launched_read(session)

    async def attach_assistant(
        self,
        *,
        backend: str,
        thread_id: str,
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
        usage: UsageSelection | None = None,
    ) -> AssistantSummary:
        """Adopt an existing backend-native thread as the assistant singleton.

        The thread is imported as-is — it resumes its own conversation and
        working directory, so the assistant charter (which lives in the managed
        workspace) does not apply. The previous thread is demoted to an ordinary
        stopped session, never deleted. Because the imported thread lives outside
        the managed workspace, a redeploy will not re-adopt it and falls back to
        a fresh assistant.
        """
        self.assistant_boot.require_done()
        if self.settings.assistant_backend() is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="the assistant is disabled",
            )
        # Import before touching the current thread so a failed import (unknown
        # thread, already imported) leaves the live assistant intact, and before
        # taking the lock: nothing bounds an import, and one that hangs must not
        # hold up a reset. The assistant always adopts a thread over the agent's
        # native transport, so no transport is pinned here.
        imported = await self.import_thread(
            backend,
            {
                "thread_id": thread_id,
                "launch_target_id": launch_target_id,
                "account_profile_id": account_profile_id,
            },
            usage=usage,
        )
        # A reset that failed during the import has restarted the setup.
        async with self._assistant_lock, self.assistant_boot.replacing():
            if (
                imported.id in self._deleting
                or self.storage.get_session(imported.id) is None
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="the thread was deleted while it was being attached",
                )
            old_id = self.assistant_session_id
            old = self.storage.get_session(old_id) if old_id is not None else None
            adopted = self.storage.update_session(
                imported.id,
                source=SessionSource.ASSISTANT,
                pinned_at=datetime.now(UTC),
            )
            self.assistant_session_id = adopted.id
            retired = self._demote_previous_assistant(old, adopted.id)
            summary = self._require_assistant_summary()
        await self._stop_retired_assistant(retired)
        return summary

    def _demote_previous_assistant(
        self, old: SessionRecord | None, new_id: str
    ) -> str | None:
        """Make the prior assistant thread an ordinary session, and return its id
        for ``_stop_retired_assistant``. Its row stays in the session list, so its
        transcript is kept: it is never deleted."""
        if old is None or old.id == new_id:
            return None
        self.storage.update_session(
            old.id, source=SessionSource.MANAGED, pinned_at=None
        )
        return old.id

    async def _stop_retired_assistant(self, session_id: str | None) -> None:
        """Stop a demoted thread, best effort. Call it without the assistant's
        lock, as a stop can hang."""
        if session_id is not None:
            with suppress(Exception):
                await self.terminate(session_id)

    async def terminate_assistant(self) -> AssistantSummary:
        """Stop the assistant thread while keeping it the pinned singleton.

        Unlike clearing context, the native thread and transcript are kept so
        ``reattach_assistant`` can resume the same conversation.
        """
        await self.assistant_boot.cancel_waiting()
        # A reattach holds the lock for as long as it restores: stop that restore
        # here, as terminating any session stops one.
        stop_restore: AbstractAsyncContextManager[None] = nullcontext()
        current = self.assistant_session_id
        if current is not None and self.restores.holds_sends(current):
            stop_restore = self.restores.closing(current)
        async with stop_restore, self._assistant_lock:
            # Again: a reset that failed while this one waited has restarted the
            # setup.
            await self.assistant_boot.cancel_waiting()
            session_id = self.assistant_session_id
            if session_id is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="the assistant is disabled",
                )
            async with (
                self.restores.closing(session_id),
                self._session_lock(session_id),
            ):
                session = self.get_session(session_id)
                if session.status != SessionStatus.EXITED:
                    await self._stop_assistant_thread(session)
            return self._require_assistant_summary()

    async def _stop_assistant_thread(self, session: SessionRecord) -> None:
        """Stop the assistant's thread. A stop that outlasts the restore timeout
        goes on, and this raises 504."""
        if not await self.restores.tear_down_within_timeout(
            session.id, partial(self._finish_assistant_stop, session)
        ):
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="the assistant is still stopping",
            )

    async def _finish_assistant_stop(self, session: SessionRecord) -> None:
        await self._terminate_agent(session)
        current = self.storage.get_session(session.id)
        # A reset can have retired the thread and recorded its stop meanwhile.
        if current is None or current.status == SessionStatus.EXITED:
            return
        await self._record_system_event(
            session.id, "Assistant terminated", status=SessionStatus.EXITED
        )
        self.storage.update_session(session.id, status=SessionStatus.EXITED)

    async def reattach_assistant(self) -> AssistantSummary:
        async with self._assistant_lock:
            self.assistant_boot.require_done()
            session_id = self.assistant_session_id
            if session_id is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="the assistant is disabled",
                )
            await self.reattach(session_id)
            return self._require_assistant_summary()

    async def dismiss_side_question(
        self, session_id: str, side_question_id: str
    ) -> None:
        session = self.get_session(session_id)
        self.availability.require(session)
        plugin = self.registry.plugin_for(session)
        await plugin.dismiss_side_question(self, session, side_question_id)

    async def fork_side_question(
        self, session_id: str, side_question_id: str
    ) -> SessionRecord:
        session = self.require_drivable(session_id)
        plugin = self.registry.plugin_for(session)
        usage_selection = self._validate_inherited_usage_selection(session, "fork")

        new_session_id = self._generate_session_id(session.backend)
        session_dir = self._session_dir(new_session_id)
        raw_log = session_dir / "raw.log"
        structured_log = session_dir / "events.jsonl"

        for src, dst in [
            (Path(session.raw_log_path), raw_log),
            (Path(session.structured_log_path), structured_log),
        ]:
            if src.exists():
                shutil.copy2(src, dst)

        title = f"{session.title or session.id} (btw)"
        new_session = await plugin.fork_side_question(
            self,
            session,
            side_question_id,
            new_session_id=new_session_id,
            title=title,
            raw_log=raw_log,
            structured_log=structured_log,
        )
        new_session = self._carry_verified_account(session, new_session)
        new_session = await self._apply_usage_selection(new_session, usage_selection)
        new_session = self._launched_read(new_session)
        await self.broadcast_session_list()
        return new_session

    async def fork_options(self, session_id: str) -> ForkOptions:
        """What a fork of the session can keep besides everything and nothing."""
        session = self.require_drivable(session_id)
        plugin = self.registry.plugin_for(session)
        if not plugin.capabilities.supports_fork or not isinstance(plugin, ForkPoints):
            return ForkOptions()
        options = await plugin.fork_options(self, session)
        if options.messages is not None:
            kept = await asyncio.to_thread(self.storage.kept_through, session_id)
            if kept is not None:
                options.messages.from_sequence = max(
                    options.messages.from_sequence, kept + 1
                )
        if (compaction := resolve_compaction(self, session)) is not None:
            options.summary = ForkSummaryOption(focus=compaction.takes_focus)
        return options

    async def fork_session(
        self, session_id: str, overrides: SessionDeriveRequest | None = None
    ) -> SessionRecord:
        session = self.require_drivable(session_id)
        plugin = self.registry.plugin_for(session)
        if not plugin.capabilities.supports_fork:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Backend {session.backend} does not support forking",
            )
        start, end = None, None
        if isinstance(overrides, SessionForkRequest):
            start, end = overrides.start, overrides.end
        overrides = overrides or SessionDeriveRequest()
        self._require_spawner(overrides.spawner_session_id)
        usage_selection = self._validate_inherited_usage_selection(session, "fork")
        # Before anything is made, so a point that cannot be honoured leaves nothing.
        plan, summary_command = await self._plan_fork(session, plugin, start, end)
        # On its own task, so that a cancelled request cannot stop a fork, or the
        # removal of a failed one, half way.
        fork = asyncio.create_task(
            self._make_empty_fork(session, overrides)
            if plan is not None and plan.kind == "nothing"
            else self._make_fork(
                session, plugin, overrides, usage_selection, plan, summary_command
            )
        )
        self._forks.add(fork)
        fork.add_done_callback(self._forks.discard)
        return await asyncio.shield(fork)

    async def _make_fork(
        self,
        session: SessionRecord,
        plugin: BackendPlugin,
        overrides: SessionDeriveRequest,
        usage_selection: UsageSelection,
        plan: ForkPlan | None,
        summary_command: str | None,
    ) -> SessionRecord:
        new_session_id = self._generate_session_id(session.backend)
        session_dir = self._session_dir(new_session_id)
        raw_log = session_dir / "raw.log"
        structured_log = session_dir / "events.jsonl"

        # Seed the forked session's log files from the parent. A fork of part of
        # it writes its own from the events it keeps.
        if plan is None:
            for src, dst in [
                (Path(session.raw_log_path), raw_log),
                (Path(session.structured_log_path), structured_log),
            ]:
                if src.exists():
                    shutil.copy2(src, dst)

        base_title = session.title or session.id
        new_title = self._claim_fork_title(session, overrides)

        try:
            new_session = await plugin.fork_session(
                self,
                session,
                new_session_id,
                new_title,
                raw_log,
                structured_log,
                plan,
            )
            new_session = self._stamp_owner(new_session, overrides)
            new_session = self._carry_verified_account(session, new_session)
            new_session = await self._apply_usage_selection(
                new_session, usage_selection
            )
        except BaseException:
            await self._discard_launch(new_session_id)
            raise
        finally:
            self._fork_titles.discard(new_title)
        if summary_command is not None:
            assert plan is not None
            await self.fork_summaries.begin(
                new_session_id,
                base_title,
                summary_command,
                fork_notes.end_words(plan),
            )
            new_session = self.get_session(new_session_id)
        new_session = self._launched_read(new_session)
        self._warm_command_completions(new_session)
        await self.broadcast_session_list()
        return new_session

    async def _make_empty_fork(
        self, source: SessionRecord, overrides: SessionDeriveRequest
    ) -> SessionRecord:
        """A fork that takes none of the conversation: a new session with the
        source's launch settings."""
        title = self._claim_fork_title(source, overrides)
        try:
            created = await self.clone_session_launch(
                source.id, overrides.model_copy(update={"title": title})
            )
        finally:
            self._fork_titles.discard(title)
        try:
            await self._record_system_event(
                created.id,
                fork_notes.forked_from(source),
                metadata=mark_important({"method": FORK_ORIGIN_METHOD}),
            )
        except BaseException:
            await self._discard_launch(created.id)
            raise
        return self._launched_read(self.get_session(created.id))

    def _claim_fork_title(
        self, source: SessionRecord, overrides: SessionDeriveRequest
    ) -> str:
        """The new fork's title, held until its session is made so that no other
        fork takes its number."""
        taken = [s.title for s in self.storage.list_sessions() if s.title]
        title = fork_notes.fork_title(source, overrides, [*taken, *self._fork_titles])
        self._fork_titles.add(title)
        return title

    async def _plan_fork(
        self,
        session: SessionRecord,
        plugin: BackendPlugin,
        start: ForkStart | None,
        end: ForkEnd | None,
    ) -> tuple[ForkPlan | None, str | None]:
        """What the fork keeps, and the compaction command that makes its summary."""
        if isinstance(start, ForkFromNothing):
            return ForkPlan(kind="nothing"), None
        if isinstance(start, ForkFromSummary):
            compaction = resolve_compaction(self, session)
            if compaction is None or not isinstance(plugin, ForkPoints):
                raise refused("this session cannot summarize itself")
            focus = start.focus.strip() if compaction.takes_focus else ""
            command = f"{compaction.command} {focus}".strip()
            if end is None:
                return ForkPlan(kind="summary"), command
            plan = await plugin.plan_fork(self, session, None, end)
            if plan.kind == "nothing":
                raise refused("there is nothing before that point to summarize")
            summarized = replace(
                plan, kind="summary", sequences=frozenset(), ends_early=True
            )
            return summarized, command
        if start is None and end is None:
            return None, None
        if not isinstance(plugin, ForkPoints):
            raise refused("this session cannot fork part of its conversation")
        plan = await plugin.plan_fork(self, session, start, end)
        return replace(plan, ends_early=end is not None), None

    async def record_fork_note(
        self,
        session_id: str,
        source: SessionRecord,
        default: str,
        plan: ForkPlan | None,
    ) -> None:
        """Note where a new fork came from, and settle it idle. A fork of part of
        a conversation says which part; one that does not keep its beginning says
        so above what it kept (``clone_transcript``)."""
        if plan is None:
            await self._record_system_event(
                session_id, default, status=SessionStatus.IDLE
            )
        elif plan.kind == "through":
            await self._record_system_event(
                session_id,
                fork_notes.origin_note(source, plan),
                status=SessionStatus.IDLE,
                metadata=mark_important({"method": FORK_ORIGIN_METHOD}),
            )
        else:
            self.storage.update_session(session_id, status=SessionStatus.IDLE)
            self._publish_session_state(session_id)

    async def _discard_launch(self, session_id: str) -> None:
        """Remove what a launch that failed left behind."""
        self._close_structured_log(session_id)
        if self.storage.get_session(session_id) is not None:
            try:
                await self.delete(session_id, force=True)
            except Exception:
                log.warning(
                    "cannot delete the failed launch %s", session_id, exc_info=True
                )
        await asyncio.to_thread(
            shutil.rmtree, self.settings.sessions_dir / session_id, ignore_errors=True
        )

    def _stamp_owner(
        self, session: SessionRecord, overrides: SessionDeriveRequest
    ) -> SessionRecord:
        fields = overrides.model_dump(
            include={"spawner_session_id", "tags"}, exclude_defaults=True
        )
        return self.storage.update_session(session.id, **fields) if fields else session

    def _require_spawner(self, spawner_session_id: str | None) -> None:
        if spawner_session_id and self.storage.get_session(spawner_session_id) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unknown spawner session: {spawner_session_id}",
            )

    async def clone_session_launch(
        self, session_id: str, overrides: SessionDeriveRequest | None = None
    ) -> SessionRecord:
        """Start a fresh managed session from a source session's launch settings.

        Backs ``/new``: reads the private source record and reuses the managed
        create pipeline so the child inherits the source's effective launch env
        (secrets included), pinned transport, and profile provenance. No events,
        thread, or transport state are copied; the child gets a new id, fresh
        title, and recomputed repo/branch metadata.
        """
        source = self.get_session(session_id)
        if self.is_assistant_session(source):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="the persistent personal-assistant session cannot be cloned",
            )
        self.availability.require(source)
        overrides = overrides or SessionDeriveRequest()
        self._require_spawner(overrides.spawner_session_id)
        usage_selection = self._validate_inherited_usage_selection(
            source, "start a new session from"
        )
        # Copy the non-secret launch fields; pin the transport so the child keeps
        # the source's channel. launch_env travels only in the private snapshot.
        request = SessionCreateRequest(
            backend=source.backend,
            cwd=source.cwd,
            launch_target_id=source.launch_target_id,
            launch_mode=source.launch_mode,
            transport=source.transport,
            title=overrides.title,
            args=list(source.args),
            config_overrides=list(source.config_overrides),
            model=source.model,
            effort=source.effort,
            permission_mode=source.permission_mode,
            account_profile_id=source.account_profile_id,
            **usage_selection.as_fields(),
        )
        snapshot = CloneLaunchSnapshot(
            launch_env=dict(source.launch_env),
            account_profile_label=source.account_profile_label,
        )
        # The spawner is stamped after create: on the request it would let a
        # source with no explicit permission mode inherit the spawner's instead.
        created = await self.create_session(request, clone_snapshot=snapshot)
        stamped = self._stamp_owner(created, overrides)
        if stamped is not created:
            await self.broadcast_session_list()
        return stamped

    async def attach_tmux(self, request: SessionAttachRequest) -> SessionRecord:
        self._require_spawner(request.spawner_session_id)
        try:
            target = await self.tmux.describe_target(request.tmux_target)
        except TmuxError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        backend = request.backend_hint or self._infer_backend(request.tmux_target)
        self.availability.require_plugins(
            self.registry.for_transport(TMUX_TRANSPORT_ID).id, backend
        )
        session_id = self._generate_session_id(backend)
        title = request.title or f"{backend} attached {target.session}"
        session_dir = self._session_dir(session_id)
        raw_log = session_dir / "raw.log"
        structured_log = session_dir / "events.jsonl"
        snapshot = await self.tmux.capture_snapshot(
            target.pane, -self.settings.tail_snapshot_lines
        )
        raw_log.write_text(snapshot, encoding="utf-8")
        await self.tmux.pipe_output(target.pane, raw_log)
        git_meta = await resolve_git_meta(target.cwd)
        session = SessionRecord(
            id=session_id,
            backend=backend,
            source=SessionSource.ATTACHED_TMUX,
            transport=TMUX_TRANSPORT_ID,
            title=title,
            spawner_session_id=request.spawner_session_id,
            cwd=target.cwd,
            repo_name=git_meta.repo_name,
            branch=git_meta.branch,
            status=SessionStatus.IDLE,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            last_event_at=datetime.now(UTC),
            raw_log_path=str(raw_log),
            structured_log_path=str(structured_log),
            transport_state={
                "tmux_session": target.session,
                "tmux_window": target.window,
                "tmux_pane": target.pane,
                "pid": target.pane_pid,
            },
        )
        self.storage.create_session(session)
        self.file_offsets[session.id] = 0
        await self._ingest_raw_output(session.id)
        await self._record_system_event(
            session.id, f"Attached to tmux target {request.tmux_target}"
        )
        self._ensure_monitor(session.id)
        return self._launched_read(session)

    async def handle_input(
        self, session_id: str, request: SessionInputRequest
    ) -> SessionRecord:
        async def send() -> SessionRecord:
            prepared = await self.prepare_input(session_id, request)
            return await self.dispatch_input(prepared)

        return await self._sends.run(session_id, request.client_id, send)

    def _shell_transport(self, session: SessionRecord) -> ShellCommands:
        transport = self.transport_for(session)
        if not isinstance(transport, ShellCommands):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="this session does not run shell commands",
            )
        return transport

    def require_shell_commands(self, session_id: str) -> None:
        self._shell_transport(self.get_session(session_id))

    async def run_shell(
        self, session_id: str, command: str, client_id: str | None = None
    ) -> SessionRecord:
        """Run ``command`` for the human, as the agent's own ``!`` does."""

        async def run() -> SessionRecord:
            session = self.require_drivable(session_id)
            transport = self._shell_transport(session)
            if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
                session = await self._reattach_session(session)
            return await self._run_shell(session, transport, command, None, client_id)

        return await self._sends.run(session_id, client_id, run)

    async def _run_shell(
        self,
        session: SessionRecord,
        transport: ShellCommands,
        command: str,
        sender_session_id: str | None,
        client_id: str | None = None,
    ) -> SessionRecord:
        """Record ``command`` as a ``!command`` message, naming the sender where
        there is one, then hand it to the agent. The agent's stream shows the
        command, and moves the status."""
        extra: dict[str, Any] = {USER_SHELL_SENT_KEY: True}
        if client_id:
            extra[CLIENT_ID_KEY] = client_id
        if sender_session_id:
            sender = self.storage.get_session(sender_session_id)
            extra[USER_SHELL_SENDER_KEY] = sender_session_id
            extra[USER_SHELL_SENDER_TITLE_KEY] = sender.title if sender else None
        sent = await self._record_user_event(
            session.id, f"!{command}", True, status=None, extra_metadata=extra
        )
        try:
            await transport.run_shell_command(session, command)
        except ShellOutputUnavailable as exc:
            # The command went to the agent, so the call does not fail.
            await self._record_system_event(
                session.id,
                f"Command sent: {exc}",
                metadata={USER_SHELL_UNSEEN_KEY: sent.sequence},
            )
        except Exception as exc:
            if isinstance(exc, HTTPException):
                reason = exc.detail
            else:
                log.warning("shell command failed", exc_info=True)
                reason = "the agent could not take the command"
            await self._record_system_event(
                session.id,
                f"Command not run: {reason}",
                metadata={USER_SHELL_REFUSED_KEY: sent.sequence},
            )
            raise
        return self.get_session(session.id)

    async def prepare_input(
        self, session_id: str, request: SessionInputRequest
    ) -> PreparedInput:
        """Checks that can fail before anything reaches the transcript or agent:
        the session exists (reattached if exited) and every attachment resolves."""
        session = self.require_drivable(session_id)
        if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            if isinstance(request, PeerInputRequest):
                session = await self._reopen_for_link(session, request)
            else:
                session = await self._reattach_session(session)
        attachments = self.resolve_attachments(session.id, request.attachments)
        return PreparedInput(session=session, request=request, attachments=attachments)

    async def _reopen_for_link(
        self, session: SessionRecord, request: PeerInputRequest
    ) -> SessionRecord:
        """Reopen ``session`` for a linked server's message, if its link may. The
        human's release of one always may."""
        if not request.released:
            self.held.refuse_ended(session, request.peer_sender.server_id)
        try:
            return await self._reattach_session(session)
        except Exception as exc:
            # Nothing has reached the agent, so the sender is told it did not
            # arrive, in the words a local sender gets where there are any.
            if isinstance(exc, HTTPException):
                detail = str(exc.detail)
            else:
                log.warning("could not reopen %s", session.id, exc_info=True)
                detail = "That session could not be reopened"
            raise RefusalError(
                status.HTTP_409_CONFLICT, detail, "link-refused"
            ) from exc

    async def dispatch_input(self, prepared: PreparedInput) -> SessionRecord:
        session = prepared.session
        request = prepared.request
        attachments = prepared.attachments
        transport = self.transport_for(session)
        if isinstance(request, ShellInputRequest):
            try:
                shell_transport = self._shell_transport(session)
            except HTTPException as exc:
                # It was held while the session could run it.
                await self._record_system_event(
                    session.id,
                    f"Command not run: {exc.detail} (`{request.text}`)",
                )
                raise
            if await transport.input_blocked(session):
                raise InputBlockedError()
            return await self._run_shell(
                session, shell_transport, request.text, request.sender_session_id
            )
        plugin = self.registry.plugin_for(session)
        if transport.is_structured:
            request = self._trust_server_completion_invocation(session, request)
            handled = await plugin.maybe_handle_input(self, session, request)
            if handled is not None:
                return handled
        if await transport.input_blocked(session) or (
            isinstance(request, PeerInputRequest)
            and not await transport.input_reaches_agent(session)
        ):
            raise InputBlockedError()
        # Flip status and record the user event before send_input so the
        # broadcast snapshot carries status=RUNNING (Claude lags otherwise —
        # nothing comes back between stdin write and first content) and so
        # the user message keeps the lowest sequence number for the turn.
        # OpenCode's POST returns only after the server has already pushed
        # SSE events; recording the user event afterward would land it last
        # in the transcript. Revert on send failure so the UI doesn't show
        # a stuck "running" state for an unsent message. Input queued behind a
        # pending approval or question does not start a turn, so the session
        # keeps waiting on the human.
        next_status = (
            SessionStatus.WAITING_INPUT
            if session.status == SessionStatus.WAITING_INPUT
            and transport.has_pending_approval(session)
            else SessionStatus.RUNNING
        )
        updated = self.storage.update_session(session.id, status=next_status)
        extra: dict[str, Any] = {}
        if request.client_id:
            extra[CLIENT_ID_KEY] = request.client_id
        if isinstance(request, PeerInputRequest):
            extra[PEER_SENDER_KEY] = request.peer_sender.model_dump(mode="json")
        sent = await self._record_user_event(
            session.id,
            request.text,
            submit=request.submit,
            status=next_status,
            attachments=[item.spec for item in attachments],
            extra_metadata=extra,
        )
        # The recorded user event now references these blobs, so exempt them
        # from the orphan sweep; then reap any earlier eager uploads this
        # session never sent.
        if attachments:
            self.attachments.mark_sent(
                session.id, [item.spec.id for item in attachments]
            )
        self.attachments.sweep(session.id, self.settings.attachment_orphan_ttl_seconds)
        try:
            await transport.send_input(session, request.text, attachments or None)
        except Exception as exc:
            # A turn can end during a failing send; undo only the status set above.
            current = self.storage.get_session(session.id)
            if current is not None and current.status == next_status:
                self.storage.restore_status(session)
            # The message recorded above did not, or may not have, reached the agent,
            # and a client that sent it must not take the record for delivery.
            if isinstance(exc, InputBlockedError):
                reason = "a dialog opened first"
            elif isinstance(exc, HTTPException):
                reason = exc.detail
            else:
                log.warning("send failed", exc_info=True)
                reason = "the agent could not take the message"
            await self._record_system_event(
                session.id,
                f"Message not delivered: {reason}",
                metadata={NOT_DELIVERED_KEY: sent.sequence},
            )
            raise
        return updated

    def resolve_attachments(
        self, session_id: str, attachment_ids: list[str] | None
    ) -> list[ResolvedAttachment]:
        if not attachment_ids:
            return []
        resolved: list[ResolvedAttachment] = []
        for attachment_id in attachment_ids:
            match = self.attachments.resolve(session_id, attachment_id)
            if match is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"attachment not found: {attachment_id}",
                )
            spec, path = match
            resolved.append(ResolvedAttachment(spec=spec, path=path))
        return resolved

    async def list_command_completions(
        self,
        session_id: str,
        *,
        trigger: str = "/",
        force_refresh: bool = False,
    ) -> list[CommandCompletion]:
        completions, _refreshing = await self.get_command_completions(
            session_id,
            trigger=trigger,
            force_refresh=force_refresh,
        )
        return completions

    async def get_command_completions(
        self,
        session_id: str,
        *,
        trigger: str = "/",
        force_refresh: bool = False,
    ) -> tuple[list[CommandCompletion], bool]:
        session = self.get_session(session_id)
        plugin = self.availability.driver(session)
        if plugin is None:
            return [], False
        key = (session.id, trigger)
        builtins = waypoint_builtin_completions(plugin.capabilities, trigger=trigger)
        if force_refresh:
            completions = await self._refresh_command_completion_cache(
                session,
                trigger=trigger,
                force_refresh=True,
            )
            return self._merge_builtins(builtins, completions), False

        cached = self._completion_cache.get(key)
        updated_at = self._completion_cache_updated_at.get(key, 0.0)
        if (
            cached is None
            or monotonic() - updated_at >= COMPLETION_REFRESH_INTERVAL_SECONDS
        ):
            self._ensure_command_completion_refresh(session, trigger=trigger)

        if cached is None:
            cached = self._fallback_command_completions(plugin, trigger=trigger)

        return (
            self._merge_builtins(builtins, cached),
            key in self._completion_refresh_tasks,
        )

    @staticmethod
    def _merge_builtins(
        builtins: list[CommandCompletion],
        plugin_completions: list[CommandCompletion],
    ) -> list[CommandCompletion]:
        if not builtins:
            return list(plugin_completions)
        # Waypoint built-ins win on name collision — the user-facing
        # `/new` should always open the Waypoint new-session UI, even
        # for backends (e.g. opencode) that also expose their own
        # backend-scoped `/new`.
        seen = {f"{item.trigger}{item.name}" for item in builtins}
        return [*builtins] + [
            item
            for item in plugin_completions
            if f"{item.trigger}{item.name}" not in seen
        ]

    async def _restore_session_and_warm_completions(
        self, plugin: Any, session: SessionRecord
    ) -> None:
        lane = (
            plugin.restore_lane(self, session)
            if isinstance(plugin, RestoreLanes)
            else None
        )
        try:
            async with self._keep_read(session.id):
                await self.restores.run(session, plugin.restore_session, lane)
        except HTTPException:
            # Closed or deleted: start nothing for this session.
            return
        refreshed = self.storage.get_session(session.id)
        if refreshed is None:
            return
        # Deliver items a dialog held before the restart, now that the restored
        # transport can report whether one is still open.
        self.held.drain({refreshed.id})
        if refreshed.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            return
        # Boot-restore warming is fire-and-forget for every persisted session,
        # so we skip remote targets to avoid fanning out SSH/plugin-list probes
        # against hosts the user may never open. New SSH sessions still warm
        # eagerly via ``create_session`` / fork; reattached ones fall back to
        # stale-while-revalidate on the first `/` press.
        self._warm_command_completions(refreshed, include_remote=False)
        self._start_context_usage_source(refreshed)
        # Boot-restore re-probe is local-only, mirroring the completion warming
        # above — remote hosts aren't fanned out to at boot. Gated on a profile
        # being set, same as launch/thread-import: an unconditional probe would
        # mass-probe the provider's rate-limit endpoint for every no-profile
        # session on every restart.
        if (
            refreshed.account_profile_id is not None
            and refreshed.launch_target_id is None
        ):
            self._schedule_verified_account_probe(
                refreshed.id,
                refreshed.backend,
                refreshed.launch_env,
                launch_target=None,
                cwd=refreshed.cwd,
            )

    def _warm_command_completions(
        self, session: SessionRecord, *, include_remote: bool = True
    ) -> None:
        if not include_remote and session.launch_target_id is not None:
            return
        try:
            transport = self.transport_for(session)
        except KeyError:
            return
        if not transport.is_structured:
            return
        for trigger in ("/", "$"):
            self._ensure_command_completion_refresh(session, trigger=trigger)

    def _ensure_command_completion_refresh(
        self, session: SessionRecord, *, trigger: str
    ) -> None:
        key = (session.id, trigger)
        task = self._completion_refresh_tasks.get(key)
        if task is not None and not task.done():
            return
        task = asyncio.create_task(
            self._refresh_command_completion_cache(
                session,
                trigger=trigger,
                force_refresh=True,
            ),
            name=f"completion-refresh-{session.id}-{trigger}",
        )
        self._completion_refresh_tasks[key] = task

        def _finish(completed: asyncio.Task[list[CommandCompletion]]) -> None:
            self._completion_refresh_tasks.pop(key, None)
            if completed.cancelled():
                return
            try:
                completed.result()
            except Exception:
                log.exception(
                    "failed to refresh command completions for session %s trigger %s",
                    session.id,
                    trigger,
                )

        task.add_done_callback(_finish)

    async def _refresh_command_completion_cache(
        self,
        session: SessionRecord,
        *,
        trigger: str,
        force_refresh: bool,
    ) -> list[CommandCompletion]:
        plugin = self.registry.plugin_for(session)
        completions = await plugin.list_command_completions(
            self,
            session,
            trigger=trigger,
            force_refresh=force_refresh,
        )
        key = (session.id, trigger)
        self._completion_cache[key] = completions
        self._completion_cache_updated_at[key] = monotonic()
        return completions

    def _fallback_command_completions(
        self,
        plugin: Any,
        *,
        trigger: str,
    ) -> list[CommandCompletion]:
        if trigger != "/":
            return []
        return static_slash_completions(plugin.id, plugin.capabilities)

    def _trust_server_completion_invocation(
        self, session: SessionRecord, request: SessionInputRequest
    ) -> SessionInputRequest:
        invocation = request.command
        if invocation is None:
            return request
        completion = self._find_cached_completion(session.id, invocation.completion_id)
        if completion is None:
            return request.model_copy(update={"command": None})
        trusted = SessionCommandInvocation(
            completion_id=completion.id,
            name=completion.name,
            arguments=invocation.arguments,
            dispatch=completion.dispatch,
            metadata=dict(completion.metadata),
        )
        return request.model_copy(update={"command": trusted})

    def _find_cached_completion(
        self, session_id: str, completion_id: str
    ) -> CommandCompletion | None:
        for (
            cached_session_id,
            _trigger,
        ), completions in self._completion_cache.items():
            if cached_session_id != session_id:
                continue
            for completion in completions:
                if completion.id == completion_id:
                    return completion
        return None

    def cached_command_completion(
        self, session_id: str, *, trigger: str, name: str
    ) -> CommandCompletion | None:
        completions = self._completion_cache.get((session_id, trigger), [])
        for completion in completions:
            if completion.name == name:
                return completion
        return None

    async def interrupt(self, session_id: str) -> SessionRecord:
        session = self.require_drivable(session_id)
        await self.transport_for(session).interrupt(session)
        await self._record_system_event(
            session.id, "Sent interrupt", status=SessionStatus.INTERRUPTED
        )
        return self.storage.update_session(session.id, status=SessionStatus.INTERRUPTED)

    async def resume(self, session_id: str) -> SessionRecord:
        session = self.require_drivable(session_id)
        # A terminated session has no live pane to wake — sending Enter to the
        # dead target would raise. Relaunch it instead, mirroring handle_input's
        # reattach guard, so "Resume" on an exited session brings it back.
        if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            return await self._reattach_session(session)
        transport = self.transport_for(session)
        # Enter on an open dialog selects its highlighted option, e.g. approving
        # a tool call or exiting at the trust prompt.
        if await transport.input_blocked(session):
            raise InputBlockedError()
        submitted = await transport.resume(session)
        # Only an Enter that submits input starts a turn.
        await self._record_system_event(
            session.id,
            "Sent resume",
            status=SessionStatus.RUNNING if submitted else None,
        )
        return self.get_session(session.id)

    async def terminate(self, session_id: str) -> SessionRecord:
        if self.get_session(session_id).source == SessionSource.ASSISTANT:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="the assistant session cannot be terminated",
            )
        # Serialized with the launch-settings switch and reattach so a terminate
        # can't interleave their terminate→restore window on the same session.
        # Either holds the lock while it restores, so restores are stopped first.
        async with self.restores.closing(session_id), self._session_lock(session_id):
            session = self.get_session(session_id)
            if session.status == SessionStatus.EXITED:
                return session
            await self._terminate_agent(session)
            await self._cancel_context_usage_source(session_id)
            await self._record_system_event(
                session.id, "Session terminated", status=SessionStatus.EXITED
            )
            self._close_structured_log(session.id)
            return self.storage.update_session(session.id, status=SessionStatus.EXITED)

    async def _terminate_agent(self, session: SessionRecord) -> None:
        # Route through the plugin: its hooks no-op when the session's adapter
        # was never started in this process.
        try:
            await self.registry.plugin_for(session).terminate_session(self, session)
        except Exception:
            # An unavailable plugin must not keep its sessions from being closed.
            if self.availability.reason(session) is None:
                raise
            log.exception("terminate failed for unavailable session %s", session.id)

    async def reattach(self, session_id: str) -> SessionRecord:
        # Explicit "reconnect this session" without sending a message.
        # Promotes the existing _reattach_session helper to a first-class
        # operation so the frontend can offer a button instead of forcing
        # users to type into a session they want to revive.
        session = self.get_session(session_id)
        return await self._reattach_session(session)

    async def refresh_rate_limit_usage(self, session_id: str) -> SessionRecord:
        session = self.get_session(session_id)
        if session.usage_limit_source == "usage_provider":
            # Refresh only the selected provider (coalesced with poll/manual
            # work); its post-refresh observer re-projects this session. Never
            # calls the agent plugin resolver for a provider-selected session.
            if self.usage_providers is not None and session.usage_provider_id:
                await self.usage_providers.refresh_one(
                    session.usage_provider_id, force=True
                )
            return self.get_session(session_id)
        plugin = self.availability.driver(session)
        if plugin is None:
            return session
        refresher = getattr(plugin, "refresh_rate_limit_usage", None)
        if callable(refresher):
            await refresher(self, session)
        return self.get_session(session_id)

    def validate_usage_limit_selection(
        self,
        source: UsageLimitSource,
        provider_id: str | None,
        account_key: str | None,
    ) -> UsageSelection:
        """Normalize + validate a usage-limit-source selection.

        Used by direct launch, preset-resolved launch, schedule create/fire, and
        the settings endpoint. ``plugin`` requires both provider fields absent;
        ``usage_provider`` requires both present, an enabled provider, and a
        currently-known account snapshot. Raises 400 on a malformed combination
        and 409 on a persisted-but-unavailable selection.
        """
        if source == "plugin":
            if provider_id is not None or account_key is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "usage_limit_source 'plugin' must not carry "
                        "usage_provider_id/usage_provider_account_key"
                    ),
                )
            return PLUGIN_USAGE_SELECTION
        if source == "usage_provider":
            if not provider_id or not account_key:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "usage_limit_source 'usage_provider' requires both "
                        "usage_provider_id and usage_provider_account_key"
                    ),
                )
            if self.usage_providers is None or (
                self.usage_providers.provider_status(provider_id) is None
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"usage provider {provider_id!r} is not enabled",
                )
            if self.usage_providers.snapshot(provider_id, account_key) is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="selected usage-provider account is not available",
                )
            return UsageSelection("usage_provider", provider_id, account_key)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid usage_limit_source: {source!r}",
        )

    async def set_usage_limit_source(
        self, session_id: str, request: UsageLimitSourceUpdateRequest
    ) -> SessionRecord:
        """Change a session's rate-limit source without restarting the agent.

        Validates + persists the selection, clears the old projection, then
        projects the new source (cached provider snapshot, or a best-effort
        plugin refresh). Never sets ``restart`` or touches the agent process.
        """
        self.get_session(session_id)  # 404 if unknown
        selection = self.validate_usage_limit_selection(
            request.usage_limit_source,
            request.usage_provider_id,
            request.usage_provider_account_key,
        )
        # Persist the selection and clear the prior projection in one write so
        # the UI never shows a stale prior-source snapshot as current.
        self.storage.update_session(session_id, **selection.stamp())
        self._publish_session_state(session_id)
        if selection.provider_id is not None:
            # Project the cached snapshot immediately (no upstream request).
            await self._project_cached_provider_usage(selection.provider_id, session_id)
        else:
            await self.refresh_rate_limit_usage(session_id)
        return self.get_session(session_id)

    async def _project_provider_sessions(
        self,
        provider_id: str,
        buckets: list[ProviderUsageSnapshot],
        provider_status: ProviderUsageStatus,
    ) -> None:
        """Post-refresh observer: re-project every session selecting this
        provider/account from the provider's current snapshot. Marks a session
        stale/unavailable when its account is missing; never falls back to
        plugin data."""
        # Most of a long history can select one provider, so the loop runs
        # between sessions.
        for session_id in self.storage.list_usage_provider_session_ids(provider_id):
            await asyncio.sleep(0)
            await self._project_provider_session(
                provider_id, session_id, buckets, provider_status
            )

    async def _project_provider_session(
        self,
        provider_id: str,
        session_id: str,
        buckets: list[ProviderUsageSnapshot],
        provider_status: ProviderUsageStatus,
    ) -> None:
        # Read just before the write, so a source switch or a delete made
        # meanwhile stands.
        session = self.storage.get_session(session_id)
        if (
            session is None
            or session.usage_limit_source != "usage_provider"
            or session.usage_provider_id != provider_id
        ):
            return
        key = session.usage_provider_account_key
        snapshot = next((snap for snap in buckets if snap.account_key == key), None)
        projection = self._build_provider_projection(session, snapshot, provider_status)
        await self.update_session_fields(session.id, rate_limit_usage=projection)

    def _build_provider_projection(
        self,
        session: SessionRecord,
        snapshot: ProviderUsageSnapshot | None,
        provider_status: ProviderUsageStatus,
    ) -> SessionRateLimitUsage:
        if snapshot is not None:
            source_label = (
                provider_status.provider_label
                if provider_status.provider_label == snapshot.account_label
                else f"{provider_status.provider_label} — {snapshot.account_label}"
            )
            return SessionRateLimitUsage(
                origin="usage_provider",
                source=snapshot.provider_type,
                source_label=source_label,
                stale=provider_status.stale,
                unavailable=False,
                updated_at=snapshot.snapshot.updated_at,
                windows=list(snapshot.snapshot.windows),
            )
        # Account is gone: retain the last-good provider projection (flipped to
        # unavailable) rather than substitute plugin data (RFC FR-8 / Non-Goal).
        existing = session.rate_limit_usage
        if existing is not None and existing.origin == "usage_provider":
            return existing.model_copy(update={"stale": True, "unavailable": True})
        return SessionRateLimitUsage(
            origin="usage_provider",
            source=provider_status.provider_type,
            source_label=f"{provider_status.provider_label} (unavailable)",
            stale=True,
            unavailable=True,
            updated_at=datetime.now(UTC),
            windows=[],
        )

    async def _reattach_session(self, session: SessionRecord) -> SessionRecord:
        self.require_drivable(session.id)
        async with self._restarting(session.id) as begin_teardown:
            return await self._reattach_locked(session.id, begin_teardown)

    @asynccontextmanager
    async def _restarting(self, session_id: str) -> AsyncIterator[Callable[[], None]]:
        """Hold the session lock while its process is replaced: sends queue until
        it is over, and its notes leave the read marker."""
        try:
            # Serialized with terminate, reattach and the launch-settings switch.
            async with self._session_lock(session_id), self._keep_read(session_id):
                session = self.get_session(session_id)
                async with self.restores.restarting(session) as begin_teardown:
                    yield begin_teardown
        finally:
            # Release what queued meanwhile.
            self.held.drain({session_id})

    async def _reattach_locked(
        self, session_id: str, begin_teardown: Callable[[], None]
    ) -> SessionRecord:
        # ERROR sessions reach this path while the prior adapter state may
        # still be in `_sessions` — the stream/process watchers emit the
        # error event but do not pop the slot. Tear it down explicitly here
        # so `_spawn` does not overwrite a live state and orphan its
        # subprocess + background tasks. terminate_session is a no-op when
        # the session id is not tracked, so this is safe for clean EXITED
        # paths too.
        # Re-read under the lock: a concurrent switch/terminate may have
        # changed the record since the caller captured it.
        session = self.get_session(session_id)
        plugin = self.registry.plugin_for(session)
        if not plugin.capabilities.supports_reattach_after_exit:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="this session cannot be reattached after exit",
            )
        await self._require_live_master(
            self._find_launch_target(session.launch_target_id), session.id
        )
        begin_teardown()
        await self.restores.tear_down(
            session.id, plugin.terminate_session(self, session)
        )
        await self._cancel_context_usage_source(session.id)
        # User-initiated retry: bypass any per-target cooldown / circuit
        # breaker so the click takes effect immediately. Plugins without
        # this opt-in hook ignore the call.
        clear_cooldown = getattr(plugin, "clear_health_for_user_retry", None)
        if clear_cooldown is not None:
            clear_cooldown(self, session)
        failure = await self.restores.run(session, plugin.restore_session)
        if isinstance(failure, HTTPException):
            raise failure
        # A restore may report its failure only through the session's status, so
        # a terminal one becomes a 400 and the frontend surfaces an error.
        refreshed = self.get_session(session.id)
        if refreshed.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"failed to reattach session ({refreshed.status})",
            )
        # Re-probe after the terminal-status check so a probe failure
        # never converts a good reattach into a 400. Gated on a profile
        # being set, same as launch/thread-import/boot-restore — a
        # no-profile session has nothing to re-verify.
        if refreshed.account_profile_id is not None:
            self._schedule_verified_account_probe(
                refreshed.id,
                refreshed.backend,
                refreshed.launch_env,
                launch_target=self._find_launch_target(refreshed.launch_target_id),
                cwd=refreshed.cwd,
            )
        self._start_context_usage_source(refreshed)
        return refreshed

    def _session_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock

    def _transport_switch_options(
        self, session: SessionRecord, caps: BackendCapabilities
    ) -> list[TransportSettingsOption]:
        """Project the interfaces a session may safely switch to.

        Switching is offered only for a managed session whose agent has a
        resumable native store (``native_thread_store`` — Claude/Codex, not
        OpenCode or a bare attached pane) and declares more than one usable
        transport. Each option carries the restart-scoped launch capabilities of
        the resulting ``(agent, transport)`` pair so the modal can gate advanced
        fields while an Interface change is staged. The current transport is
        listed first so the controlled select is valid before any change.
        """
        if session.source == SessionSource.ATTACHED_TMUX:
            return []
        # An agent with no resumable native store cannot prove a switch keeps the
        # conversation, so it advertises none (agent-agnostic OpenCode exclusion).
        if not caps.native_thread_store:
            return []
        safe_targets: list[str] = []
        for transport_id in self.registry.supported_transports(session.backend):
            if transport_id == session.transport:
                continue
            try:
                pair_caps = self.registry.capabilities_for_pair(
                    session.backend, transport_id
                )
            except KeyError:
                continue
            driver_id = self.registry.resolve(session.backend, transport_id).id
            if driver_id in self.availability.failures:
                continue
            # Use the same predicate the switch gate enforces, so a projected
            # target can't be rejected with a confusing 400 on apply.
            if not (
                pair_caps.supports_reattach_after_exit
                and pair_caps.supports_launch_settings_with_restart
            ):
                continue
            safe_targets.append(transport_id)
        if not safe_targets:
            return []
        options: list[TransportSettingsOption] = []
        for transport_id in [session.transport, *safe_targets]:
            try:
                pair_caps = self.registry.capabilities_for_pair(
                    session.backend, transport_id
                )
            except KeyError:
                continue
            options.append(
                TransportSettingsOption(
                    id=transport_id,
                    supports_launch_settings_with_restart=(
                        pair_caps.supports_launch_settings_with_restart
                        and pair_caps.supports_reattach_after_exit
                    ),
                    supports_account_profile_with_restart=(
                        pair_caps.supports_account_profile_with_restart
                    ),
                    supports_custom_args=pair_caps.supports_custom_cli_args,
                    supports_config_overrides=pair_caps.supports_config_overrides,
                )
            )
        return options

    def get_launch_settings(self, session_id: str) -> LaunchSettingsResponse:
        session = self.get_session(session_id)
        self.availability.require(session)
        caps = self.registry.capabilities_for(session)
        launch_target = self._find_launch_target(session.launch_target_id)
        profiles = redacted_profile_metadata(
            self.settings, session.backend, launch_target
        )
        # A bare attached tmux pane advertises the restart capability at the
        # transport level, but Waypoint does not own the process, so it cannot
        # honestly restart-and-resume it. Mirror the runtime gate here.
        is_attached_tmux = session.source == SessionSource.ATTACHED_TMUX
        supports_launch_settings_with_restart = (
            caps.supports_launch_settings_with_restart
            and caps.supports_reattach_after_exit
            and not is_attached_tmux
        )
        # An attached pane's derived account-profile capability is True (its
        # agent has a config-dir env var), but Waypoint doesn't own the process,
        # so force it false — else the modal renders a profile picker it can't
        # honestly apply (the terminal overflow now opens this modal).
        supports_account_profile_with_restart = (
            caps.supports_account_profile_with_restart and not is_attached_tmux
        )
        transport_options = self._transport_switch_options(session, caps)
        config_dir_env_var = caps.config_dir_env_var
        protected_keys = protected_launch_env_keys(
            config_dir_env_var, session.account_profile_id
        )
        return LaunchSettingsResponse(
            backend=session.backend,
            transport=session.transport,
            launch_target_id=session.launch_target_id,
            account_profile_id=session.account_profile_id,
            account_profile_label=session.account_profile_label,
            account_profiles=[cast(Any, meta) for meta in profiles],
            args=list(session.args),
            config_overrides=list(session.config_overrides),
            # Redacted: only the env keys, never their (possibly secret) values.
            launch_env_keys=sorted(session.launch_env.keys()),
            protected_launch_env_keys=protected_keys,
            config_dir_env_var=config_dir_env_var,
            supports_custom_args=caps.supports_custom_cli_args,
            supports_config_overrides=caps.supports_config_overrides,
            supports_account_profile_with_restart=(
                supports_account_profile_with_restart
            ),
            supports_launch_settings_with_restart=(
                supports_launch_settings_with_restart
            ),
            transport_options=transport_options,
            supports_transport_switch_with_restart=len(transport_options) > 1,
            requires_restart=True,
        )

    async def update_launch_settings(
        self, session_id: str, request: LaunchSettingsUpdateRequest
    ) -> SessionRecord:
        """Apply restart-scoped launch-settings edits via terminate → restore.

        Serialized per session. When the account profile changes it flushes any
        running turn, ensures the target profile can see the native transcript,
        and probes the target account before terminating; after restore it
        re-probes and rolls back to the prior settings if the account didn't
        actually change. See the RFC (docs/… issue #230) for the state machine.
        """
        self.require_drivable(session_id)
        lock = self._session_lock(session_id)
        if lock.locked():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="another lifecycle operation is in progress for this session",
            )
        async with self._restarting(session_id) as begin_teardown:
            await self._update_launch_settings_locked(
                session_id, request, begin_teardown
            )
        await self.broadcast_session_list()
        return self.get_session(session_id)

    def _has_durable_conversation(self, session_id: str) -> bool:
        """Whether a fresh native thread could discard visible conversation context."""
        return any(
            event.kind in {EventKind.USER_INPUT, EventKind.AGENT_OUTPUT}
            for event in self.storage.list_events(session_id)
        )

    async def _update_launch_settings_locked(
        self,
        session_id: str,
        request: LaunchSettingsUpdateRequest,
        begin_teardown: Callable[[], None],
    ) -> None:
        session = self.get_session(session_id)
        plugin = self.registry.plugin_for(session)
        agent_plugin = self.registry.get(session.backend)
        caps = self.registry.capabilities_for(session)
        target_transport = (
            request.transport
            if "transport" in request.model_fields_set and request.transport is not None
            else session.transport
        )
        transport_changing = target_transport != session.transport
        # Gate restart-scoped capability checks on the pair the session will run
        # as after the switch; operate/terminate the current process through the
        # current pair. For a non-switch these are the same composed caps.
        gate_caps = (
            self.registry.capabilities_for_pair(session.backend, target_transport)
            if transport_changing
            else caps
        )
        fresh_thread_restarter: FreshThreadRestarting | None = None
        copy_again: Callable[[], ThreadAvailability] | None = None
        turn_flushed = False
        # A pending approval/question can't be carried to another interface; note
        # its cancellation so the transition is observable in the transcript.
        had_pending_input = session.status == SessionStatus.WAITING_INPUT
        if session.status == SessionStatus.STARTING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="cannot change launch settings while the session is STARTING",
            )
        if session.source == SessionSource.ATTACHED_TMUX:
            # Waypoint does not own the process behind a bare attached pane, so
            # it cannot restart-and-resume it; the transport still advertises
            # the restart capability, so guard here rather than trusting caps.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="cannot change launch settings for an attached tmux session",
            )
        if transport_changing:
            # Only interfaces the server projects as safe targets are accepted;
            # recompute under the lock rather than trusting the client. The set
            # excludes attached panes, agents without a resumable native store
            # (OpenCode), and single-usable-transport agents.
            valid_targets = {
                option.id for option in self._transport_switch_options(session, caps)
            }
            if target_transport not in valid_targets:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"cannot switch {session.backend} to interface "
                        f"{target_transport!r}: not an offered switch target"
                    ),
                )
        if not (
            gate_caps.supports_launch_settings_with_restart
            and gate_caps.supports_reattach_after_exit
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{session.backend} does not support restart-applied launch settings",
            )
        if not request.restart:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="restart must be true to change a running session's launch settings",
            )

        launch_target = self._find_launch_target(session.launch_target_id)
        fields = request.model_fields_set
        selected_profile_id = (
            request.account_profile_id
            if "account_profile_id" in fields
            else session.account_profile_id
        )
        profile_changing = (
            "account_profile_id" in fields
            and request.account_profile_id != session.account_profile_id
            and request.account_profile_id is not None
        )
        clearing_profile = (
            "account_profile_id" in fields
            and request.account_profile_id is None
            and session.account_profile_id is not None
        )
        if profile_changing and not gate_caps.supports_account_profile_with_restart:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{session.backend} does not support account-profile switching",
            )
        # Validated before anything destructive.
        chosen_usage = (
            None
            if (choice := request.usage_choice) is None
            else self.validate_usage_limit_selection(*choice)
        )

        native_thread_id: str | None = None
        if transport_changing:
            # v1 requires a durably-persisted native thread: the switch is a pure
            # resume onto the target interface. Non-destructive, so run before any
            # teardown — an unpersisted thread is rejected while the session is
            # untouched (FR5: never silently start fresh over recorded events).
            native_thread_id = agent_plugin.native_thread_id(session)
            thread_config_dir = config_dir_for(caps, session.launch_env)
            # A native-thread-store agent (gated by the switch-options projection)
            # implements the launch contract; guard for mypy and defensiveness.
            persisted = (
                bool(native_thread_id)
                and isinstance(agent_plugin, AgentLaunchContract)
                and await agent_plugin.conversation_exists(
                    cast(str, native_thread_id),
                    session.cwd,
                    launch_target,
                    config_dir=thread_config_dir,
                )
            )
            if not persisted:
                if self._has_durable_conversation(session.id):
                    detail = (
                        "cannot switch interface: the native thread has no "
                        "persisted transcript but this session has conversation "
                        "events, so switching would lose context"
                    )
                else:
                    detail = (
                        "cannot switch interface: send a message first so the "
                        "conversation is persisted before changing interface"
                    )
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=detail
                )

        if launch_target is not None:
            # Clean 409 ``ssh-master-required`` for a dead password master
            # before any destructive step (the frontend prompts + retries).
            await self._require_live_master(launch_target, session.id)
            await self._warm_remote_home_for_profile(
                launch_target, session.backend, selected_profile_id
            )

        if request.args is not None and not caps.supports_custom_cli_args:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{session.backend} does not support custom CLI args",
            )
        if request.config_overrides is not None and not caps.supports_config_overrides:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{session.backend} does not support config overrides",
            )
        new_args = (
            list(request.args) if request.args is not None else list(session.args)
        )
        new_config_overrides = (
            list(request.config_overrides)
            if request.config_overrides is not None
            else list(session.config_overrides)
        )
        new_env = dict(session.launch_env)
        for key in request.env_unset:
            if key == SESSION_ID_ENV_KEY:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"cannot unset {SESSION_ID_ENV_KEY}",
                )
            new_env.pop(key, None)
        new_env.update(request.env_set)
        # Profile owns its config-dir env key (strips any raw value); re-applied
        # even when unchanged so an env edit can't shadow it.
        new_env, resolved_label = self._apply_account_profile_env(
            session.backend, new_env, selected_profile_id, launch_target
        )
        new_profile_label = resolved_label if selected_profile_id is not None else None
        # ``_apply_account_profile_env`` leaves the config-dir key untouched for
        # no profile, so a cleared profile's key would otherwise persist and
        # keep resolving to that account. Drop it to fall back to the default.
        if clearing_profile and caps.config_dir_env_var is not None:
            new_env.pop(caps.config_dir_env_var, None)
        # Reject before the destructive terminate/restore if the target profile's
        # config dir would strand this session on an interactive first-run prompt
        # (``caps`` is the session's composed transport capability).
        self._ensure_profile_config_dir_ready(
            session.backend, caps, new_env, selected_profile_id, launch_target
        )

        old_launch_env = dict(session.launch_env)
        config_dir_key = caps.config_dir_env_var
        verified_account_fields: dict[str, Any] = {}
        if profile_changing:
            profile = self._require_account_profile(
                session.backend, cast(str, request.account_profile_id), launch_target
            )
            # Verify the account *before* any destructive step. A probe
            # authenticates from launch_env (not the live process), so the
            # target account is fully knowable now — reject here, while the
            # session is still untouched, rather than after terminating. (A
            # post-restore re-probe would read the same launch_env and so is
            # tautological; the account is fixed by the env we verify here.)
            target_probe = await probe_account(
                self,
                session.backend,
                new_env,
                launch_target=launch_target,
                cwd=session.cwd,
            )
            if target_probe is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="could not verify the target account before switching",
                )
            # Stamp verified_account_* from the probe already run above — no
            # second probe. Unlike the other population points, which probe
            # off the response path, this is the only synchronous stamp.
            verified_account_fields = {
                "verified_account_key": target_probe.account_key,
                "verified_account_label": target_probe.account_label,
                "verified_account_probed_at": datetime.now(UTC),
            }
            if profile.expected_account_key:
                if target_probe.account_key != profile.expected_account_key:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"target account {target_probe.account_key!r} does not "
                            f"match the profile's expected account "
                            f"{profile.expected_account_key!r}"
                        ),
                    )
            else:
                # No expected key: refuse a switch that wouldn't actually change
                # the account (e.g. macOS keeps credentials in the Keychain, so
                # moving the config dir changes settings but not the account) —
                # persisting it as a switch would be a false success.
                current_probe = await probe_account(
                    self,
                    session.backend,
                    old_launch_env,
                    launch_target=launch_target,
                    cwd=session.cwd,
                )
                if (
                    current_probe is not None
                    and current_probe.account_key == target_probe.account_key
                ):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            "the target profile resolves to the same account as the "
                            "current one, so switching its config dir would not change "
                            "the account (set expected_account_key if this is intended)"
                        ),
                    )
            # Account verified — now flush a running turn so the native
            # transcript is complete before the transcript step / termination.
            if session.status in {SessionStatus.RUNNING, SessionStatus.WAITING_INPUT}:
                await self.transport_for(session).interrupt(session)
                session = self.storage.update_session(
                    session.id, status=SessionStatus.INTERRUPTED
                )
                await self.transport_for(session).flush_before_restart(session)
                turn_flushed = True
            if config_dir_key:
                # ``config_dir_for`` reads only launch_env — no ``os.environ``
                # fallback for remote (the backend host's env is meaningless on
                # the remote target); local keeps the existing host-env fallback
                # for a session that never had an explicit override.
                current_config_dir = config_dir_for(caps, old_launch_env)
                if launch_target is None:
                    current_config_dir = current_config_dir or os.environ.get(
                        config_dir_key
                    )
                    if current_config_dir is None and isinstance(
                        plugin, DefaultConfigDirProviding
                    ):
                        current_config_dir = plugin.default_config_dir()
                target_config_dir = config_dir_for(caps, new_env)
                if target_config_dir:
                    fs: TranscriptFilesystem = (
                        LocalTranscriptFilesystem()
                        if launch_target is None
                        else RemoteTranscriptFilesystem(launch_target)
                    )
                    try:
                        # Off-thread: the remote fs does blocking SSH I/O
                        # (~8-15 round-trips), which would freeze the event
                        # loop for every other session; the local fs is fast
                        # but wrapping uniformly keeps one code path.
                        copy_thread = partial(
                            ensure_thread_available,
                            plugin,
                            session,
                            current_config_dir=current_config_dir,
                            target_config_dir=target_config_dir,
                            policy=profile.transcript_policy,
                            shared_transcript_dir=profile.shared_transcript_dir,
                            native_thread_store=caps.native_thread_store,
                            fs=fs,
                        )
                        transcript_availability = await asyncio.to_thread(copy_thread)
                    except TranscriptUnavailableError as exc:
                        await self.broadcast_session_list()
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"cannot switch account profile: {exc}",
                        ) from exc
                    if transcript_availability == ThreadAvailability.UNPERSISTED:
                        if self._has_durable_conversation(session.id):
                            await self.broadcast_session_list()
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=(
                                    "cannot switch account profile: the native thread "
                                    "has no persisted transcript but this session has "
                                    "conversation events, so starting fresh would lose context"
                                ),
                            )
                        if transport_changing:
                            # A fresh restart resumes nothing, so it can't hand a
                            # thread across a transport boundary; the fresh path
                            # would also run on the current plugin, not the target.
                            # Reject the combined change rather than relaunch the
                            # target transport with the source driver.
                            await self.broadcast_session_list()
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=(
                                    "cannot combine an interface switch with a profile "
                                    "change that starts a fresh thread; switch the "
                                    "interface and the profile in separate steps"
                                ),
                            )
                        if not isinstance(plugin, FreshThreadRestarting):
                            await self.broadcast_session_list()
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=(
                                    "cannot switch account profile: "
                                    f"{unpersisted_thread_error(profile.transcript_policy)}"
                                ),
                            )
                        fresh_thread_restarter = plugin
                    elif profile.transcript_policy == "copy_thread_on_switch":
                        copy_again = copy_thread

        # A cleared profile must not keep stale provenance; null the triple
        # here. A profile change stamps it from the probe above; other edits
        # leave it empty, so persisted values stay untouched.
        if clearing_profile:
            verified_account_fields = {
                "verified_account_key": None,
                "verified_account_label": None,
                "verified_account_probed_at": None,
            }

        # Flush a running turn before teardown for any restart-resume that hasn't
        # already (the profile branch flushes after account-verify). A transport
        # switch of a RUNNING/WAITING session interrupts here so the native
        # transcript includes the settled final turn at handoff.
        if not turn_flushed and session.status in {
            SessionStatus.RUNNING,
            SessionStatus.WAITING_INPUT,
        }:
            await self.transport_for(session).interrupt(session)
            session = self.storage.update_session(
                session.id, status=SessionStatus.INTERRUPTED
            )
            await self.transport_for(session).flush_before_restart(session)
            turn_flushed = True

        # For a transport switch, reset transport_state to the neutral,
        # agent-owned handoff payload (the native thread id) and discard the old
        # driver's pane/adapter keys; the target transport rebuilds its own state
        # in restore_session from this id plus the persisted launch fields.
        transport_state_fields: dict[str, Any] = {}
        if transport_changing:
            transport_state_fields["transport"] = target_transport
            transport_state_fields["transport_state"] = (
                {"thread_id": native_thread_id} if native_thread_id else {}
            )

        # Terminate → persist new settings → restore. terminate/restore cycle the
        # rate-limit watcher; restore rebuilds env from the persisted record, so
        # the account is fixed by the (already-verified) launch_env. Mark the
        # record EXITED before restore: the process is gone, and a pane-wrapping
        # transport (claude_tty) only relaunches on an EXITED reattach — without
        # this it would take the boot-time branch, keep the dead pane, and reject
        # the next input with "can't find pane". Native transports (claude_cli,
        # codex) relaunch unconditionally, so this is a no-op for them. The old
        # (current) plugin tears down; the target plugin restores.
        begin_teardown()
        await self.restores.tear_down(
            session.id, plugin.terminate_session(self, session)
        )
        await self._cancel_context_usage_source(session.id)
        if copy_again is not None:
            # The agent wrote on until it ended, an interrupted reply included.
            with self.restores.between_processes(session.id):
                await asyncio.sleep(_AGENT_EXIT_SECONDS)
                try:
                    await asyncio.to_thread(copy_again)
                except Exception:  # the session starts on the first copy
                    log.warning(
                        "cannot bring the copy of %s's transcript up to date",
                        session.id,
                        exc_info=True,
                    )
        # Read again: a source change takes no session lock, so one may have
        # landed since the switch began.
        current_usage = UsageSelection.of(self.get_session(session.id))
        usage_selection = chosen_usage or (
            profile_default.after_profile_switch(
                self.usage_providers,
                current_usage,
                self._profile_usage_provider(
                    session.backend,
                    session.account_profile_id,
                    session.launch_target_id,
                ),
                self._profile_usage_provider(
                    session.backend, selected_profile_id, session.launch_target_id
                ),
            )
            if profile_changing or clearing_profile
            else current_usage
        )
        usage_fields = (
            usage_selection.stamp() if usage_selection != current_usage else {}
        )
        self.storage.update_session(
            session.id,
            status=SessionStatus.EXITED,
            args=new_args,
            config_overrides=new_config_overrides,
            launch_env=new_env,
            account_profile_id=selected_profile_id,
            account_profile_label=new_profile_label,
            **transport_state_fields,
            **verified_account_fields,
            **usage_fields,
        )
        restored_session = self.get_session(session.id)
        target_plugin = self.registry.resolve(session.backend, target_transport)
        failure = await self.restores.run(
            restored_session,
            (
                fresh_thread_restarter.restart_unpersisted_session
                if fresh_thread_restarter is not None
                else target_plugin.restore_session
            ),
        )
        # After the restore: publishing a row that reads EXITED drops a pane
        # session from the live list.
        if usage_fields and usage_selection.provider_id is not None:
            await self._project_cached_provider_usage(
                usage_selection.provider_id, session.id
            )
        if isinstance(failure, HTTPException):
            raise failure
        refreshed = self.get_session(session.id)
        if refreshed.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            # Restore failed: keep the new settings on the record (per the RFC —
            # a rollback here could flip back to an already-rate-limited account)
            # and surface the terminal state so the user can reattach.
            await self.broadcast_session_list()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"restore failed after applying launch settings "
                    f"({refreshed.status}); settings kept, reattach to retry"
                ),
            )
        # Restored on the chosen model.
        if leaving := refreshed.leaving_fallback():
            refreshed = self.storage.update_session(session.id, **leaving)
        self._start_context_usage_source(refreshed)
        # A transport switch resumes onto a target that may tail from EOF, so
        # rebase the retained snapshot's window to the durable model now rather
        # than waiting for the next assistant message. Under the lifecycle lock;
        # the helper re-reads the fresh session to avoid racing the new tailer.
        if transport_changing:
            await self._rebase_context_usage(session.id)
        if transport_changing:
            note = (
                f"Session interface changed from {plugin.label} to "
                f"{target_plugin.label}"
            )
        elif selected_profile_id is not None and profile_changing:
            note = f"Session restarted with account profile {new_profile_label}"
        else:
            note = "Session restarted with new launch settings"
        await self._record_system_event(session.id, note)
        if transport_changing and had_pending_input:
            await self._record_system_event(
                session.id,
                "Pending approval was cancelled by the interface change; "
                "re-run the request on the new interface if needed",
            )

    def delete_exited_sessions(self) -> int:
        """Start a background sweep deleting every exited session.

        Returns how many sessions the sweep queued, or 0 when a sweep is
        already running. Each deletion is the same work as a single
        ``delete``; running them off the request keeps a large history from
        holding one HTTP call open, and clients follow progress through the
        list broadcasts each deletion publishes.
        """
        if self._delete_exited_task is not None and not self._delete_exited_task.done():
            return 0
        session_ids = self.storage.list_exited_session_ids(
            exclude_sources=(SessionSource.ASSISTANT.value,)
        )
        if not session_ids:
            return 0
        self._delete_exited_task = asyncio.create_task(
            self._delete_exited_sweep(session_ids)
        )
        return len(session_ids)

    async def _delete_exited_sweep(self, session_ids: list[str]) -> int:
        deleted = 0
        for session_id in session_ids:
            if self._delete_exited_stopping:
                break
            # Re-check right before deleting: delete() terminates a session that
            # is no longer exited, and one revived mid-sweep must survive.
            session = self.storage.get_session(session_id)
            if session is None or session.status != SessionStatus.EXITED:
                continue
            # A restart reads exited for a while, and holds this lock.
            if self._session_lock(session_id).locked():
                continue
            try:
                await self.delete(session_id)
            except Exception:
                log.warning(
                    "failed to delete exited session %s", session_id, exc_info=True
                )
                continue
            deleted += 1
            await asyncio.sleep(0)
        return deleted

    async def delete(
        self,
        session_id: str,
        *,
        force: bool = False,
        prune_branches: bool = False,
        actor_session_id: str | None = None,
    ) -> None:
        session = self.get_session(session_id)
        if session.source == SessionSource.ASSISTANT:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="the assistant session cannot be deleted",
            )
        plugin = self.availability.driver(session)
        self._deleting.add(session_id)
        try:
            await self._delete_row(session, plugin, force=force)
        finally:
            self._deleting.discard(session_id)
        # Marked once the row is gone, so the next flush drops the session.
        self.asks.mark_dirty(session_id)
        # If this session ran `manager init` for any project(s), it owns those
        # managers; tear their state down with it so no orphaned backlog lingers.
        self.managers.deinit_owned_by(session_id)
        # Drop the per-session lock along with the record so the registry
        # doesn't grow unbounded over a long-lived server's session churn.
        self._session_locks.pop(session_id, None)
        self.tool_pictures.forget(session_id)
        self.session_presence.drop_session(session_id)
        self.context_watch.forget(session_id)
        self.fork_summaries.forget(session_id)
        # Drop this session's blackboard posts along with its record. The prune's
        # broadcast carries the deleting actor so the reaping session (a manager
        # reaping a child) is self-excluded from its own broad board wake.
        pruned = self.storage.prune_board_for_session(session_id)
        # Drop any scheduled messages queued for the now-deleted session; the
        # scheduled_messages FK is declarative only (foreign_keys pragma is off).
        await self.scheduler.purge_session_messages(session_id)
        if plugin is not None:
            plugin.on_session_deleted(self, session)
        await self.broadcast_session_list()
        if pruned:
            await self._publish_board_update(None, author_session_id=actor_session_id)
        # What can take long, off the loop and after everyone has heard.
        # Another session recording the folder took it over, so leave it alone.
        if (
            session.worktree_path is not None
            and not self.storage.sessions_recording_worktree(session.worktree_path)
        ):
            await run_cleanup(
                remove_worktree,
                session.worktree_path,
                prune_branches=prune_branches,
            )
        await self.purge_deleted_session(session_id)

    async def _delete_row(
        self, session: SessionRecord, plugin: BackendPlugin | None, *, force: bool
    ) -> None:
        """Stop a session being deleted and drop its row."""
        session_id = session.id
        if session.status != SessionStatus.EXITED:
            if force:
                # Last-resort path for sessions whose adapter is wedged
                # (e.g. SSH stuck and the plugin's terminate path can't
                # complete). Best-effort terminate, then drop the row no
                # matter what.
                with suppress(Exception):
                    await self.terminate(session_id)
            else:
                await self.terminate(session_id)
        # terminate() covers the non-EXITED path; cover the already-EXITED
        # case (natural exit never called terminate()) here.
        await self._cancel_context_usage_source(session_id)
        self._close_structured_log(session_id)
        self.questions.forget(session_id)
        # Optional async cleanup hook; not part of the BackendPlugin protocol.
        # Run it BEFORE deleting the row so it can read fresh side-question state
        # under lock and honor a concurrent fork-promotion that claimed an aside
        # (and now owns its fork thread) rather than deleting that fork file.
        cleanup = getattr(plugin, "cleanup_side_questions_on_delete", None)
        if cleanup is not None and asyncio.iscoroutinefunction(cleanup):
            await cleanup(self, session)
        self.storage.delete_session_record(session_id)

    async def purge_deleted_session(self, session_id: str) -> None:
        """Purge what a session whose record is gone left behind, off the loop."""
        # Drained after the purge, a queued fact would stay for good.
        if self.telemetry_ingester is not None:
            self.telemetry_ingester.forget(session_id)
        await run_cleanup(self._purge_leftovers, session_id)

    def _purge_leftovers(self, session_id: str) -> None:
        """Remove what a deleted session's row left behind."""
        self.attachments.discard(session_id)
        self.storage.purge_session_data(session_id, self._purge_stop)

    async def _purge_deleted_sessions(self, session_ids: list[str]) -> None:
        """Finish the purges a stop or crash cut short."""
        for session_id in session_ids:
            if self._purge_stop.is_set():
                return
            try:
                await run_cleanup(self._purge_leftovers, session_id)
            except Exception:
                log.exception("could not purge deleted session %s", session_id)

    async def post_board_entry(
        self, channel: str, request: BoardPostRequest
    ) -> BoardEntry:
        author_label: str | None = None
        if request.author_session_id is not None:
            session = self.storage.get_session(request.author_session_id)
            if session is not None:
                author_label = session.title
        entry = self.storage.add_board_entry(
            channel,
            request.text,
            key=request.key,
            author_session_id=request.author_session_id,
            author_label=author_label,
            metadata=request.metadata,
        )
        await self._publish_board_update(
            channel,
            author_session_id=request.author_session_id,
            kind=entry.metadata.get("kind"),
        )
        return entry

    def list_board_entries(
        self, channel: str, *, since: int | None = None, key: str | None = None
    ) -> list[BoardEntry]:
        return self.storage.list_board_entries(channel, since=since, key=key)

    def read_board_channel(
        self, channel: str, *, log_limit: int | None = None, before: int | None = None
    ) -> tuple[list[BoardEntry], int]:
        return self.storage.read_board_channel(
            channel, log_limit=log_limit, before=before
        )

    def list_board_channels(self) -> list[BoardChannel]:
        return self.storage.list_board_channels()

    async def clear_board_channel(
        self,
        channel: str,
        keep_last: int | None = None,
        *,
        actor_session_id: str | None = None,
    ) -> int:
        removed = self.storage.clear_board_channel(channel, keep_last=keep_last)
        await self._publish_board_update(channel, author_session_id=actor_session_id)
        return removed

    async def delete_board_channel(
        self, channel: str, *, actor_session_id: str | None = None
    ) -> int:
        removed = self.storage.delete_board_channel(channel)
        await self._publish_board_update(None, author_session_id=actor_session_id)
        return removed

    async def delete_board_entry(
        self, channel: str, entry_id: int, *, actor_session_id: str | None = None
    ) -> bool:
        deleted = self.storage.delete_board_entry(channel, entry_id)
        if deleted:
            await self._publish_board_update(
                channel, author_session_id=actor_session_id
            )
        return deleted

    async def update_board_entry(
        self, channel: str, entry_id: int, request: BoardEntryUpdateRequest
    ) -> BoardEntry | None:
        entry = self.storage.update_board_entry(
            channel,
            entry_id,
            request.text,
            request.metadata,
            merge=request.merge,
            unset=request.unset,
        )
        if entry is not None:
            await self._publish_board_update(
                channel,
                author_session_id=request.author_session_id,
                kind=entry.metadata.get("kind"),
            )
        return entry

    async def _publish_board_update(
        self,
        channel: str | None,
        *,
        author_session_id: str | None = None,
        kind: str | None = None,
    ) -> None:
        # ``channel=None`` means "the board changed broadly" (e.g. a session
        # delete pruned posts across channels); clients refetch what they show.
        await self.broadcast.publish(
            SessionEnvelope(type="board_update", payload={"channel": channel})
        )
        # Self-exclusion: a caller that identifies itself via ``author_session_id``
        # (a post's author, or a manager clearing/deleting/pruning its own board) is
        # never woken; an unattributed mutation (``author_session_id`` None) wakes
        # every matching subscriber. Board wakes are glob-scoped, not owner-scoped, so
        # no ``owner_session_id``. ``kind`` (the post's ``kind=`` meta) lets a
        # kind-filtered subscriber skip a post it does not watch.
        self._spawn_wake_dispatch(
            channel=channel,
            is_inbox=False,
            actor_session_id=author_session_id,
            kind=kind,
        )

    # ───────────────────────────── Inbox ─────────────────────────────

    def _enrich_inbox_ref(self, ref: InboxAttachmentRef) -> InboxAttachmentRef:
        match = self.attachments.resolve(ref.session_id, ref.attachment_id)
        return ref.described_by(match[0] if match is not None else None)

    def _notification_suppression_reason(
        self, intent: NotificationIntent
    ) -> SuppressionReason | None:
        """Return why a notification is suppressed, or ``None``."""
        if not self.settings.notifications.allows_intent(intent.kind):
            return "signal_disabled"
        if intent.source_session_id is not None and intent.kind != "inbox":
            session = self.storage.get_session(intent.source_session_id)
            if session is not None and session.source == SessionSource.TELEMETRY:
                return "internal_telemetry_session"
            if self.session_presence.is_active(intent.source_session_id):
                return "active_session_presence"
        return None

    async def post_inbox_item(self, request: InboxPostRequest) -> InboxItem:
        from_label: str | None = None
        if request.from_session_id is not None:
            session = self.storage.get_session(request.from_session_id)
            if session is not None:
                from_label = session.title
        # Resolve every outbound attachment block, then pin each against a
        # preallocated id before the row is exposed. An unresolvable ref is a 422
        # that creates no item; a failure after pinning releases what it pinned.
        item_id = uuid.uuid4().hex
        blocks: list[InboxBlockInput] = [
            (
                block.model_copy(
                    update={"ref": self._resolve_outbound_inbox_ref(block.ref)}
                )
                if isinstance(block, InboxAttachmentBlockInput)
                else block
            )
            for block in request.blocks
        ]
        refs_by_session = self._refs_by_session(
            (block.ref.session_id, block.ref.attachment_id)
            for block in blocks
            if isinstance(block, InboxAttachmentBlockInput)
        )
        notify = (
            self.notifications
            if self.notifications is not None
            and self.notifications.has_targets()
            and self.settings.notifications.allows_intent("inbox")
            else None
        )
        try:
            for session_id, attachment_ids in refs_by_session.items():
                self.attachments.mark_inbox_references(
                    session_id, item_id, attachment_ids
                )
            if notify is not None:
                item = self.storage.create_inbox_item_with_notifications(
                    from_session_id=request.from_session_id or "",
                    from_label=from_label,
                    subject=request.subject,
                    blocks=blocks,
                    make_deliveries=lambda created: notify.delivery_rows(
                        intent_from_inbox_item(created)
                    ),
                    item_id=item_id,
                )
            else:
                item = self.storage.create_inbox_item(
                    from_session_id=request.from_session_id or "",
                    from_label=from_label,
                    subject=request.subject,
                    blocks=blocks,
                    item_id=item_id,
                )
        except Exception:
            for session_id, attachment_ids in refs_by_session.items():
                self.attachments.release_inbox_references(
                    session_id, item_id, attachment_ids
                )
            raise
        # The row is durable and its refs protected past this point; the wake is a
        # side effect on committed state, so it stays outside the rollback guard.
        if notify is not None:
            notify.wake()
        # The author (a session filing its own item) is not woken; a human/UI
        # post carries no session id, so its subscribers are woken.
        return await self._publish_inbox_update(
            item, actor_session_id=request.from_session_id or None
        )

    @staticmethod
    def _refs_by_session(refs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = defaultdict(list)
        for session_id, attachment_id in refs:
            grouped[session_id].append(attachment_id)
        return grouped

    def _resolve_outbound_inbox_ref(
        self, ref: InboxAttachmentRef
    ) -> InboxAttachmentRef:
        # An outbound display attachment must resolve at post time.
        match = self.attachments.resolve(ref.session_id, ref.attachment_id)
        if match is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "inbox attachment not found: "
                    f"{ref.session_id}/{ref.attachment_id}"
                ),
            )
        return ref.described_by(match[0])

    async def get_inbox_item(self, item_id: str) -> InboxItem | None:
        return await self.served_inbox.get(item_id)

    async def list_inbox_items(
        self,
        *,
        status: InboxStatus | None = None,
        query: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> InboxListResponse:
        return await self.served_inbox.page(
            status=status, query=query, limit=limit, cursor=cursor
        )

    async def submit_inbox_block(
        self,
        item_id: str,
        block_id: str,
        *,
        answer: dict[str, Any] | None = None,
        reply: InboxReplyInput | None = None,
        actor_session_id: str | None = None,
    ) -> InboxItem | None:
        if reply is not None:
            reply = reply.model_copy(
                update={
                    "attachments": [
                        self._enrich_inbox_ref(ref) for ref in reply.attachments
                    ]
                }
            )
        result = self.storage.submit_inbox_block(
            item_id, block_id, answer=answer, reply=reply
        )
        if result is None:
            return None
        item, changed = result
        # A no-op submit (neither answer nor reply) leaves the item untouched;
        # don't re-broadcast to every client.
        if not changed:
            return await self.get_inbox_item(item_id)
        return await self._publish_inbox_update(item, actor_session_id=actor_session_id)

    async def mark_inbox_read(
        self, item_id: str, *, actor_session_id: str | None = None
    ) -> InboxItem | None:
        prior = self.storage.get_inbox_item(item_id)
        result = self.storage.mark_inbox_read(item_id)
        if result is None:
            return None
        item, changed = result
        # A repeat read is a no-op; don't re-broadcast to every client.
        if not changed:
            return await self.get_inbox_item(item_id)
        # A no-action item resolves on first read (OPEN → RESOLVED): an
        # actionable change that wakes the owner. A plain read only stamps
        # read_at (refreshes the badge) and must not wake the owner.
        resolved_on_read = (
            prior is not None
            and prior.status == InboxStatus.OPEN
            and item.status == InboxStatus.RESOLVED
        )
        return await self._publish_inbox_update(
            item, actor_session_id=actor_session_id, wake=resolved_on_read
        )

    def _release_inbox_attachment_refs(
        self,
        refs_by_item: dict[str, list[tuple[str, str]]],
        deleted_ids: list[str],
    ) -> None:
        # Release the pins of the rows actually deleted, re-exposing each source
        # upload to the sweep once nothing else references it.
        deleted = set(deleted_ids)
        for item_id, refs in refs_by_item.items():
            if item_id not in deleted:
                continue
            for session_id, attachment_ids in self._refs_by_session(refs).items():
                self.attachments.release_inbox_references(
                    session_id, item_id, attachment_ids
                )

    async def delete_inbox_item(self, item_id: str) -> bool:
        refs = self.storage.inbox_attachment_block_refs([item_id])
        deleted = self.storage.delete_inbox_item(item_id)
        if deleted:
            self._release_inbox_attachment_refs(refs, [item_id])
            await self._publish_inbox_deleted(item_id)
        return deleted

    async def delete_inbox_items(self, item_ids: list[str]) -> list[str]:
        refs = self.storage.inbox_attachment_block_refs(item_ids)
        deleted = self.storage.delete_inbox_items(item_ids)
        self._release_inbox_attachment_refs(refs, deleted)
        for item_id in deleted:
            await self._publish_inbox_deleted(item_id)
        return deleted

    async def delete_resolved_inbox_items(self) -> list[str]:
        # Snapshot refs before deletion: the rows are gone by the time
        # delete_resolved returns the ids it removed.
        refs = self.storage.inbox_attachment_block_refs(
            self.storage.resolved_inbox_item_ids()
        )
        deleted = self.storage.delete_resolved_inbox_items()
        self._release_inbox_attachment_refs(refs, deleted)
        for item_id in deleted:
            await self._publish_inbox_deleted(item_id)
        return deleted

    def unresolved_inbox_count(self) -> int:
        return self.storage.unresolved_inbox_count()

    async def _publish_inbox_update(
        self, item: InboxItem, *, actor_session_id: str | None = None, wake: bool = True
    ) -> InboxItem:
        # Two channels: a global ``inbox_update`` carrying the fresh unresolved
        # count (drives the cross-session badge) plus the full item on the
        # per-item stream so a connected ``inbox wait`` resumes. ``wake=False``
        # publishes the refresh without waking the owner (a plain read).
        # Returns the item as published, or as given where it was deleted meanwhile.
        # Clients apply frames as they come, so nothing may wait between this read
        # and the frame.
        if (current := await self.served_inbox.get(item.id)) is not None:
            item = current
            await self.broadcast.publish(
                SessionEnvelope(
                    type="inbox_update",
                    payload={
                        "item_id": item.id,
                        "unresolved_count": self.storage.unresolved_inbox_count(),
                        "deleted": False,
                        "item": item.model_dump(mode="json"),
                    },
                ),
                inbox_id=item.id,
            )
        # Wake only the item's owner — the session that filed it and waits on a
        # reply — self-excluding the mutating actor. ``from_session_id`` is ""
        # for a human-posted item, which owns no session and so wakes nobody.
        if wake:
            self._spawn_wake_dispatch(
                channel=None,
                is_inbox=True,
                actor_session_id=actor_session_id,
                owner_session_id=item.from_session_id or None,
            )
        return item

    async def _publish_inbox_deleted(self, item_id: str) -> None:
        # Deletion is a terminal outcome for a waiter (``gone``); publish on both
        # the global badge channel and the per-item stream.
        count = self.storage.unresolved_inbox_count()
        await self.broadcast.publish(
            SessionEnvelope(
                type="inbox_update",
                payload={
                    "item_id": item_id,
                    "unresolved_count": count,
                    "deleted": True,
                    "item": None,
                },
            ),
            inbox_id=item_id,
        )

    # ────────────────────── Board/inbox-triggered wake ──────────────────────

    def register_wake(
        self, session_id: str, request: WakeRegisterRequest
    ) -> WakeSubscription:
        self.get_session(session_id)  # 404 on an unknown session
        sub = WakeSubscription(
            id=f"wake-{secrets.token_hex(4)}",
            session_id=session_id,
            channel_globs=list(request.channel_globs),
            kinds=list(request.kinds),
            wake_on_inbox=request.wake_on_inbox,
            created_at=datetime.now(UTC),
        )
        return self.storage.create_wake_subscription(sub)

    def list_wakes(self, session_id: str) -> list[WakeSubscription]:
        self.get_session(session_id)
        return self.storage.list_wake_subscriptions_for_session(session_id)

    def unregister_wake(self, session_id: str, sub_id: str) -> bool:
        return self.storage.delete_wake_subscription(sub_id)

    def _spawn_wake_dispatch(
        self,
        *,
        channel: str | None,
        is_inbox: bool,
        actor_session_id: str | None,
        owner_session_id: str | None = None,
        kind: str | None = None,
    ) -> None:
        task = asyncio.create_task(
            self._dispatch_subscription_wakes(
                channel=channel,
                is_inbox=is_inbox,
                actor_session_id=actor_session_id,
                owner_session_id=owner_session_id,
                kind=kind,
            )
        )
        self._wake_tasks.add(task)
        task.add_done_callback(self._wake_tasks.discard)

    async def _dispatch_subscription_wakes(
        self,
        *,
        channel: str | None,
        is_inbox: bool,
        actor_session_id: str | None,
        owner_session_id: str | None = None,
        kind: str | None = None,
    ) -> None:
        for sub in self.storage.list_wake_subscriptions():
            if actor_session_id is not None and sub.session_id == actor_session_id:
                continue  # self-exclusion (both axes)
            if is_inbox:
                if not sub.wake_on_inbox:
                    continue
                # Owner-scoped: only the session that filed the item is woken on
                # a reply/read; a broad inbox mutation with no owner wakes nobody.
                if owner_session_id is None or sub.session_id != owner_session_id:
                    continue
            elif not self._board_glob_matches(channel, sub.channel_globs):
                continue
            # Kind-filtered subscription: skip only a definite mismatch. Empty
            # kinds wake on all; a broad change or an unkinded post (kind None)
            # wakes on the channel match.
            elif sub.kinds and kind is not None and kind not in sub.kinds:
                continue
            try:
                self._wake(sub.session_id)
            except Exception:
                log.exception("wake dispatch failed", extra={"session": sub.session_id})

    @staticmethod
    def _board_glob_matches(channel: str | None, globs: list[str]) -> bool:
        # A broad change (``channel is None``) wakes every board subscriber; a
        # concrete channel is fnmatched against the subscriber's globs.
        if not globs:
            return False
        if channel is None:
            return True
        return any(fnmatch.fnmatch(channel, glob) for glob in globs)

    def _wake(self, session_id: str) -> None:
        session = self.storage.get_session(session_id)
        # Never resurrect a stopped session.
        if session is None or session.status in {
            SessionStatus.EXITED,
            SessionStatus.ERROR,
        }:
            return
        # A task per subscriber: neither the poster nor another subscriber waits
        # on this send.
        task = asyncio.create_task(self._deliver_wake(session_id))
        self._wake_tasks.add(task)
        task.add_done_callback(self._wake_tasks.discard)

    async def _deliver_wake(self, session_id: str) -> None:
        try:
            await self.held.deliver(
                session_id,
                SessionInputRequest(text=WAKE_INPUT_TEXT),
                HeldMessageOrigin.WAKE,
            )
        except UnsentMessageKeptError as exc:
            log.warning("wake for session %s: %s", session_id, exc.detail)
        except Exception:
            log.exception("wake delivery failed", extra={"session": session_id})

    def wake_eligible(self, session: SessionRecord) -> bool:
        if session.status == SessionStatus.IDLE:
            return True
        if session.status != SessionStatus.WAITING_INPUT:
            return False
        # WAITING_INPUT is overloaded: finished-turn vs. mid-turn awaiting an
        # approval. Deliver only when no approval is outstanding.
        try:
            return not self.transport_for(session).has_pending_approval(session)
        except Exception:
            return False

    async def set_permission_mode(self, session_id: str, mode: str) -> SessionRecord:
        session = self.require_drivable(session_id)
        plugin = self.registry.plugin_for(session)
        caps = plugin.capabilities
        if not (
            caps.supports_set_permission_mode_inline
            or caps.supports_set_permission_mode_with_restart
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"permission mode is not supported for {session.backend}",
            )
        validated = plugin.validate_permission_mode(mode)
        if validated is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="permission mode is required",
            )
        async with self._keep_read(session_id):
            await plugin.apply_permission_mode(self, session, validated)
        updated = self.storage.update_session(session_id, permission_mode=validated)
        await self.broadcast_session_list()
        self.asks.mark_dirty(session_id)
        return updated

    async def _rebase_context_usage(
        self, session_id: str, *, model: str | None = None
    ) -> None:
        """Rebase a session's context-window denominator without a new turn.

        Dispatched on the AGENT plugin (``registry.get(session.backend)``) so a
        single agent implementation covers all its transports; a plugin that
        doesn't implement ``ContextUsageRebasing`` is a no-op. Idempotent: when
        the rebased snapshot equals the stored one (e.g. the native adapter
        already refreshed it during ``apply_model``), nothing is written, so no
        duplicate broadcast is produced. Callers own the surrounding broadcast.
        """
        session = self.get_session(session_id)
        plugin = self.registry.get(session.backend)
        if not isinstance(plugin, ContextUsageRebasing):
            return
        rebased = plugin.rebase_context_usage(session, model=model)
        if rebased is None or rebased == session.context_usage:
            return
        self.storage.update_session(session_id, context_usage=rebased)
        log.debug(
            "rebased context usage",
            extra={
                "session_id": session_id,
                "old_window": (
                    session.context_usage.context_window_tokens
                    if session.context_usage
                    else None
                ),
                "new_window": rebased.context_window_tokens,
                "source": rebased.source,
            },
        )

    async def set_model(
        self, session_id: str, model: str | None, *, allow_restart: bool = True
    ) -> SessionRecord:
        """Change the session's model. A pick of the chosen model while the agent
        runs another switches back, in place where the transport can. Without
        ``allow_restart`` a change that would restart the session raises
        ``RestartRequiredError`` instead."""
        session = self.require_drivable(session_id)
        cleaned = model.strip() if isinstance(model, str) and model.strip() else None
        plugin = self.registry.plugin_for(session)
        caps = plugin.capabilities
        # Model can be applied inline (native adapter) or via a session restart
        # (claude_tty respawns the pane with the new --model). Mirror the
        # set_effort gate so a restart-only transport isn't rejected here.
        if not (caps.supports_set_model_inline or caps.supports_set_model_with_restart):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"model selection is not supported for {session.backend}",
            )
        async with self._keep_read(session_id):
            await self._apply_model(plugin, session, cleaned, allow_restart)
        # Read again: Claude may have switched while the model was applied.
        self.storage.update_session(
            session_id, model=cleaned, **self.get_session(session_id).leaving_fallback()
        )
        # Refresh the window immediately for restart-style transports (claude_tty
        # tails from EOF and won't otherwise update until the next turn). A no-op
        # for the native adapter, which already rebased during apply_model. Only
        # for an explicit selection: clearing to the agent default (model=None)
        # would otherwise rebase to an unknown window and blank a valid pill —
        # the transport's own apply_model already carries the default's window.
        if cleaned is not None:
            await self._rebase_context_usage(session_id, model=cleaned)
        updated = self.get_session(session_id)
        await self.broadcast_session_list()
        return updated

    async def _apply_model(
        self,
        plugin: BackendPlugin,
        session: SessionRecord,
        model: str | None,
        allow_restart: bool,
    ) -> None:
        outcome: SwitchBackOutcome | None = None
        switching_back = session.fallback_model is not None and model == session.model
        transport = self.transport_for(session)
        # An exited session has no pane to pick in; the change relaunches it.
        if (
            switching_back
            and isinstance(transport, InPlaceSwitchBack)
            and session.status != SessionStatus.EXITED
        ):
            outcome = await transport.switch_back_in_place(session)
            if outcome is SwitchBackOutcome.SWITCHED:
                return
            # A terminate ends the pane before it marks the session, under this lock.
            async with self._session_lock(session.id):
                session = self.get_session(session.id)
            # A restart would relaunch a session terminated during the pick.
            if session.status == SessionStatus.EXITED:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="session is not running; resume it to change its model",
                )
        caps = plugin.capabilities
        if (
            not allow_restart
            and caps.supports_set_model_with_restart
            and (model != session.model or session.fallback_model is not None)
        ):
            raise RestartRequiredError(attempted=outcome is SwitchBackOutcome.FAILED)
        await plugin.apply_model(self, session, model)

    async def record_system_event(
        self, session_id: str, text: str, metadata: dict[str, Any] | None = None
    ) -> None:
        """Add a note of Waypoint's own to the session's transcript."""
        await self._record_system_event(session_id, text, metadata=metadata)

    async def set_effort(self, session_id: str, effort: str | None) -> SessionRecord:
        session = self.require_drivable(session_id)
        cleaned = effort.strip() if isinstance(effort, str) and effort.strip() else None
        plugin = self.registry.plugin_for(session)
        # Effort can be applied inline (Codex) or via a session restart
        # (Claude respawns the CLI with the new --effort). Plugins that
        # support neither (tmux) raise from `apply_effort`; we keep the
        # explicit gate here so the dispatcher returns a clean 400
        # without exercising the plugin path.
        caps = plugin.capabilities
        if not (
            caps.supports_set_effort_inline or caps.supports_set_effort_with_restart
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"effort selection is not supported for {session.backend}",
            )
        async with self._keep_read(session_id):
            announce = await plugin.apply_effort(self, session, cleaned)
            # Restart-style swaps short-circuit when the value is unchanged
            # (apply_effort returns False); skip the storage write/broadcast
            # in that case so we don't churn for nothing.
            if not announce and not caps.supports_set_effort_inline:
                return session
            if announce:
                await self._record_system_event(
                    session_id,
                    plugin.effort_swap_message(cleaned),
                    status=SessionStatus.IDLE,
                )
        updated = self.storage.update_session(session_id, effort=cleaned)
        await self.broadcast_session_list()
        return updated

    async def list_backend_models(
        self,
        backend: str,
        launch_target_id: str | None = None,
        include_hidden: bool = False,
        account_profile_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.registry.has_backend(backend):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unknown backend: {backend}",
            )
        plugin = self.registry.get(backend)
        return await plugin.list_models(
            self,
            launch_target_id=launch_target_id,
            include_hidden=include_hidden,
            account_profile_id=account_profile_id,
        )

    async def set_title(self, session_id: str, title: str) -> SessionRecord:
        session = self.get_session(session_id)
        if session.title == title:
            return session
        updated = self.storage.update_session(session_id, title=title)
        await self.broadcast_session_list()
        return updated

    async def set_tags(
        self, session_id: str, set_tags: dict[str, str], unset: list[str]
    ) -> SessionRecord:
        session = self.get_session(session_id)
        new_tags = {**session.tags, **set_tags}
        for key in unset:
            new_tags.pop(key, None)
        if new_tags == session.tags:
            return session
        updated = self.storage.update_session(session_id, tags=new_tags)
        await self.broadcast_session_list()
        return updated

    async def set_pinned(self, session_id: str, pinned: bool) -> SessionRecord:
        session = self.get_session(session_id)
        pinned_at = datetime.now(UTC) if pinned else None
        if (session.pinned_at is None) == (pinned_at is None):
            return session
        updated = self.storage.update_session(session_id, pinned_at=pinned_at)
        await self.broadcast_session_list()
        return updated

    def set_focus(self, session_id: str, enabled: bool) -> SessionRecord:
        session = self.get_session(session_id)
        if session.focus == enabled:
            return session
        updated = self.storage.update_session(session_id, focus=enabled)
        self._publish_session_state(session_id)
        if not enabled:
            self.held.drain({session_id})
        return updated

    def set_task_dock_dismissed(
        self, session_id: str, sequence: int | None
    ) -> SessionRecord:
        session = self.get_session(session_id)
        if session.task_dock_dismissed_sequence == sequence:
            return session
        updated = self.storage.update_session(
            session_id, task_dock_dismissed_sequence=sequence
        )
        self._publish_session_state(session_id)
        return updated

    async def answer_question(
        self,
        session_id: str,
        answer: str,
        tool_use_id: str | None = None,
        answers: list[dict[str, Any]] | None = None,
    ) -> SessionRecord:
        session = self.require_drivable(session_id)
        plugin = self.registry.plugin_for(session)
        return await plugin.answer_question(self, session, answer, tool_use_id, answers)

    async def cancel_question(
        self, session_id: str, tool_use_id: str | None
    ) -> SessionRecord:
        return await self.questions.cancel(
            self.require_drivable(session_id), tool_use_id
        )

    async def approve(
        self, session_id: str, request: SessionApprovalRequest
    ) -> SessionRecord:
        session = self.require_drivable(session_id)
        transport = self.transport_for(session)
        if transport.is_structured:
            handled = await transport.respond_to_approval(
                session, request.decision, request.text, request.approval_id
            )
            if not handled:
                raise request_closed("no pending approval request", session_id)
            # Stay WAITING_INPUT if more approvals remain so the pager stays
            # visible; flip to RUNNING only once the queue fully drains.
            next_status = (
                SessionStatus.WAITING_INPUT
                if transport.has_pending_approval(session)
                else SessionStatus.RUNNING
            )
            updated = self.storage.update_session(session.id, status=next_status)
            await self._record_system_event(
                session.id,
                f"Approval response sent: {request.decision}",
                status=next_status,
                metadata=(
                    {"approval_id": request.approval_id}
                    if request.approval_id
                    else None
                ),
            )
            plugin = self.registry.plugin_for(session)
            await plugin.post_approval(self, session)
            return updated
        await transport.respond_to_approval(session, request.decision, request.text)
        return self.get_session(session_id)

    async def approve_plan(
        self, session_id: str, request: SessionPlanApprovalRequest
    ) -> SessionRecord:
        session = self.require_drivable(session_id)
        plugin = self.registry.plugin_for(session)
        if not plugin.capabilities.supports_plan_approval:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"plan approval is not supported for {session.backend}",
            )
        return await plugin.approve_plan(
            self, session, request.plan_item_id, request.decision, request.text
        )

    async def session_events(
        self, session_id: str, cursor: int | None = None
    ) -> list[EventRecord]:
        self.get_session(session_id)
        # A transcript can be long: read it off the loop, beside writes.
        return await run_read(
            self.storage.read_beside_writes,
            lambda view: view.list_events(session_id, cursor),
        )

    async def session_events_page(
        self,
        session_id: str,
        *,
        message_limit: int,
        before_sequence: int | None = None,
    ) -> EventsPageResponse:
        """Return a paginated window of events spanning ``message_limit``
        logical chat messages, plus a `has_more` flag.

        Pagination units are *visible* chat entries, not raw events:
        Codex streams a single agent reply into hundreds of deltas, so
        capping by raw count would mean one click of "Load older" yields
        no new bubble (the bubble's leading text shifts but nothing new
        appears). The storage paginator groups events by
        ``_logical_message_key`` (item_id for agent_output and tool
        pairs, per-event otherwise) so N messages reliably surface N
        entries regardless of backend chattiness.

        - ``before_sequence is None`` → tail mode: latest N messages.
        - ``before_sequence is not None`` → up to N messages older than
          that sequence (used by the chat view's "Load older").
        """
        self.get_session(session_id)
        # Only the tail request carries the sticky todo snapshot; older pages
        # leave it None so the client never clobbers a valid pre-window todo.
        events, has_more, latest_todo = await run_read(
            self.storage.events_window,
            session_id,
            message_limit=message_limit,
            before_sequence=before_sequence,
        )
        pending_questions = None
        if before_sequence is None:
            pending_questions = self.questions.compute(session_id)
            # Reconcile off the request path: the flusher records closures for
            # questions the provider ended and pushes the corrected snapshot.
            self.questions.mark_dirty(session_id)
        return EventsPageResponse(
            events=events,
            has_more=has_more,
            latest_todo=latest_todo,
            pending_questions=pending_questions,
        )

    def launch_target_summaries(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for target in self.ssh_targets.values():
            summaries.append(
                {
                    "id": target.id,
                    "name": target.name,
                    "kind": "ssh",
                    "supported_backends": target.supported_plugins(),
                    "default_backend": target.resolve_default_backend(
                        self.settings.default_backend
                    ),
                    "default_cwd": target.default_cwd,
                    "auth": target.ssh_auth,
                    "connected": self.ssh_master.is_connected_cached(target),
                    "default_launch_env_by_backend": {
                        backend: self._default_launch_env(backend, target)
                        for backend in target.supported_plugins()
                    },
                    # Only agent backends that host profiles produce a non-empty
                    # list, so transports/opencode are omitted (agent-ids only).
                    "account_profiles_by_backend": {
                        backend: profiles
                        for backend in target.supported_plugins()
                        if (
                            profiles := redacted_profile_metadata(
                                self.settings, backend, target
                            )
                        )
                    },
                }
            )
        return summaries

    async def connect_launch_target(
        self, target_id: str, password: str
    ) -> SshMasterStatus:
        target = self._find_launch_target(target_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown launch target"
            )
        if not target.requires_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="launch target does not use password auth",
            )
        return await self.ssh_master.connect(target, password)

    async def launch_target_status(self, target_id: str) -> SshMasterStatus:
        target = self._find_launch_target(target_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown launch target"
            )
        connected = (
            await self.ssh_master.is_connected(target)
            if target.requires_password
            else True
        )
        return SshMasterStatus(
            target_id=target.id, auth=target.ssh_auth, connected=connected
        )

    async def disconnect_launch_target(self, target_id: str) -> None:
        target = self._find_launch_target(target_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="unknown launch target"
            )
        if target.requires_password:
            await self.ssh_master.disconnect(target)

    def _resolve_launch_target(
        self,
        launch_target_id: str | None,
        backend: str,
    ) -> SshLaunchTargetConfig | None:
        if not launch_target_id:
            return None
        launch_target = self.ssh_targets.get(launch_target_id)
        if launch_target is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="unknown launch target"
            )
        if not launch_target.supports(backend):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="launch target does not support backend",
            )
        return launch_target

    def _find_launch_target(
        self, launch_target_id: str | None
    ) -> SshLaunchTargetConfig | None:
        if not launch_target_id:
            return None
        return self.ssh_targets.get(launch_target_id)

    def remote_probe_blocked(self, launch_target_id: str | None) -> bool:
        """True when a pre-launch SSH probe (thread/model enumeration) must be
        skipped because the target needs a password and its ControlMaster is not
        up. Otherwise the picker SSHes to an unreachable host on every load —
        codex fails with ``Permission denied`` and opencode blocks on its
        server-start timeout, both surfacing as "load failed" in the UI.
        """
        target = self._find_launch_target(launch_target_id)
        return bool(
            target
            and target.requires_password
            and not self.ssh_master.is_connected_cached(target)
        )

    async def _require_live_master(
        self,
        launch_target: SshLaunchTargetConfig | None,
        session_id: str | None = None,
    ) -> None:
        """Refuse a request on a password-auth target whose ControlMaster is not
        up, naming the target to connect.
        """
        if launch_target is None or not launch_target.requires_password:
            return
        if not await self.ssh_master.is_connected(launch_target):
            raise RefusalError(
                status.HTTP_409_CONFLICT,
                "ssh-master-required",
                "ssh-master-required",
                session_id=session_id,
                launch_target_id=launch_target.id,
            )

    async def _record_user_event(
        self,
        session_id: str,
        text: str,
        submit: bool,
        status: SessionStatus | None = SessionStatus.RUNNING,
        extra_metadata: dict[str, Any] | None = None,
        attachments: list[AttachmentSpec] | None = None,
    ) -> EventRecord:
        metadata: dict[str, Any] = {"submit": submit}
        if status is not None:
            metadata["status"] = status
        if attachments:
            metadata["attachments"] = [
                spec.model_dump(mode="json") for spec in attachments
            ]
        if extra_metadata:
            metadata.update(extra_metadata)
        event = EventRecord(
            session_id=session_id,
            ts=datetime.now(UTC),
            kind=EventKind.USER_INPUT,
            text=text,
            metadata=metadata,
            sequence=self.storage.next_sequence(session_id),
        )
        persisted = self.storage.append_event(event)
        self._append_structured_log(session_id, persisted)
        await self._publish_event(persisted)
        return persisted

    async def seed_thread_history(
        self,
        session_id: str,
        reader: Callable[[], Awaitable[list[EventRecord]]],
        *,
        enabled: bool,
    ) -> int:
        """Replay imported thread history into a freshly-created session.

        Agent plugins call this from ``import_thread`` after ``create_session``
        and before recording the "Imported…" note, passing a ``reader`` that
        reads the native thread and converts it into ``EventRecord``s. The
        converter is agent-specific (it shares helpers with, but is not, the
        live ``normalize.py`` — historical snapshots must re-add the user turns
        and full assistant text the live path streams on other channels); this
        method owns the transport-agnostic seed and its failure handling.

        When ``enabled`` is false this is a no-op (the transcript stays empty and
        the agent merely resumes its own context). Any failure to read or
        convert history is swallowed: the import still succeeds as a plain
        resume, with a system note explaining history was unavailable. Returns
        the number of events seeded.
        """
        # Every import routes through here, so stamp the adoption marker that
        # makes token-usage coverage report "tracked since" (the adopted thread
        # had prior turns Waypoint never metered). Merge to keep other keys.
        session = self.storage.get_session(session_id)
        if session is not None and not session.transport_state.get("adopted_thread"):
            merged = {**session.transport_state, "adopted_thread": True}
            self.storage.update_session(session_id, transport_state=merged)
        if not enabled:
            return 0
        try:
            events = await reader()
            for event in events:
                event.text, _ = await self._capture(
                    session_id, event.kind, event.text, event.metadata
                )
        except Exception:
            log.exception("failed to import thread history for %s", session_id)
            await self._record_system_event(
                session_id,
                "Prior conversation history could not be imported; "
                "the session resumes without it.",
            )
            return 0
        # The session can have been deleted while its files were saved.
        if self.storage.get_session(session_id) is None:
            self.attachments.discard(session_id)
            return 0
        if not events:
            return 0
        persisted = self.storage.seed_events(session_id, events)
        for event in persisted:
            self._append_structured_log(session_id, event)
        return len(persisted)

    async def _record_system_event(
        self,
        session_id: str,
        text: str,
        status: SessionStatus | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        # Work a session started, such as an import, can end after its delete.
        if self.storage.get_session(session_id) is None:
            return
        event_metadata = dict(metadata or {})
        status, awaiting = self.questions.settle_idle(
            session_id, status, event_metadata.get("tool_use_id")
        )
        if awaiting:
            event_metadata[AWAITING_ANSWER_KEY] = True
        if status is not None:
            event_metadata["status"] = status
        event = EventRecord(
            session_id=session_id,
            ts=datetime.now(UTC),
            kind=EventKind.SYSTEM_NOTE,
            text=text,
            metadata=event_metadata,
            sequence=self.storage.next_sequence(session_id),
        )
        persisted = self.storage.append_event(event)
        self._append_structured_log(session_id, persisted)
        await self._publish_event(persisted)
        if status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            await self._cancel_context_usage_source(session_id)

    async def update_session_fields(
        self, session_id: str, *, publish: bool = True, **updates: Any
    ) -> SessionRecord:
        # Central origin-ownership guard: a ``rate_limit_usage`` write must match
        # the session's selected source. This lets structured adapters keep
        # publishing native (plugin-origin) snapshots safely while a provider is
        # selected, and stops the provider observer from overwriting a session
        # switched back to plugin. Clearing to ``None`` is always allowed.
        if (
            "rate_limit_usage" in updates
            and updates["rate_limit_usage"] is not None
            and not self._rate_limit_origin_allowed(session_id, updates)
        ):
            updates = {k: v for k, v in updates.items() if k != "rate_limit_usage"}
            if not updates:
                return self.get_session(session_id)
        if "status" in updates:
            status, awaiting = self.questions.settle_idle(
                session_id, updates["status"], None
            )
            updates = {**updates, "status": status}
            if awaiting:
                updates["awaiting_answer"] = True
        session = self.storage.update_session(session_id, **updates)
        if self.telemetry_ingester is not None and (
            "context_usage" in updates or "rate_limit_usage" in updates
        ):
            self.telemetry_ingester.derive_from_session_update(session, updates)
        if publish:
            self._publish_session_state(session_id)
        return session

    def _rate_limit_origin_allowed(
        self, session_id: str, updates: dict[str, Any]
    ) -> bool:
        incoming = updates["rate_limit_usage"]
        if isinstance(incoming, SessionRateLimitUsage):
            incoming_origin = incoming.origin
        elif isinstance(incoming, dict):
            incoming_origin = incoming.get("origin", "plugin")
        else:
            return True  # unknown shape — let storage handle it
        # Expected origin comes from the same update when it also carries a new
        # selection (the set-source path persists both together), else from the
        # session's currently-persisted selection.
        source = updates.get("usage_limit_source")
        if source is None:
            source = self.get_session(session_id).usage_limit_source
        expected = "usage_provider" if source == "usage_provider" else "plugin"
        return incoming_origin == expected

    def session_update_callback(
        self,
    ) -> Callable[[str, dict[str, Any], bool], Awaitable[SessionRecord]]:
        async def _update_session_fields(
            session_id: str, updates: dict[str, Any], publish: bool
        ) -> SessionRecord:
            return await self.update_session_fields(
                session_id, publish=publish, **updates
            )

        return _update_session_fields

    def _token_usage_init(
        self, session: SessionRecord, observed_at: datetime
    ) -> "TokenUsageInit":
        """Coverage seed for a session's first token-usage record.

        Claims the whole session only when metered from turn one; anything that
        adopted prior native history (imports, attached tmux, or sessions
        predating the ledger) can honestly claim only "tracked since".
        """
        is_from_birth = (
            session.source in {SessionSource.MANAGED, SessionSource.ASSISTANT}
            and not session.transport_state.get("adopted_thread")
            and not session.transport_state.get("pretracked_tokens")
        )
        if is_from_birth:
            return TokenUsageInit(
                coverage="entire_waypoint_session",
                observed_from=session.created_at,
            )
        return TokenUsageInit(coverage="tracked_since", observed_from=observed_at)

    async def publish_token_usage_record(
        self,
        session_id: str,
        record: "TokenUsageRecord",
        *,
        publish: bool = True,
    ) -> None:
        """Fold one per-turn record into the durable session token aggregate.

        Additive only — never touches ``context_usage``, so a swallowed failure
        can't drop the snapshot or interrupt the turn.
        """
        if not record.record_id:
            # An identity-less event can't key a ledger row (a "" key would
            # collapse distinct turns), so skip aggregation.
            log.debug(
                "token usage record rejected: missing identity",
                extra={"session_id": session_id, "source": record.source},
            )
            return
        try:
            session = self.storage.get_session(session_id)
            if session is None:
                return
            init = self._token_usage_init(session, record.observed_at)
            self.storage.record_token_usage(session_id, record, init=init)
        except Exception:
            log.debug(
                "failed to record token usage",
                extra={"session_id": session_id},
                exc_info=True,
            )
            return
        if self.telemetry_ingester is not None:
            self.telemetry_ingester.derive_from_token_record(session, record)
        if publish:
            self._publish_session_state(session_id)

    def token_usage_callback(
        self,
    ) -> Callable[[str, "TokenUsageRecord", bool], Awaitable[None]]:
        async def _publish_token_usage(
            session_id: str, record: "TokenUsageRecord", publish: bool
        ) -> None:
            await self.publish_token_usage_record(session_id, record, publish=publish)

        return _publish_token_usage

    async def _publish_event(self, event: EventRecord) -> None:
        await self.broadcast.publish(
            SessionEnvelope(
                type="event",
                payload={"event": event.model_dump(mode="json")},
            ),
            session_id=event.session_id,
        )
        self._derive_telemetry_from_event(event)
        self.questions.note_event(event)
        self.asks.note_event(event)
        self.fork_summaries.observe(event)
        self._follow_presence(event.session_id, event.ts)
        self._publish_session_state(event.session_id)
        # Backend-neutral idle wake: the just-persisted event's canonical status
        # already updated the session record (see Storage._insert_event), so a
        # status of ``idle`` means an idle message batch may now be deliverable.
        metadata = event.metadata if isinstance(event.metadata, dict) else {}
        if metadata.get("status") == SessionStatus.IDLE:
            self.scheduler.notify_idle(event.session_id, event.ts)
        if event.kind == EventKind.APPROVAL_REQUEST:
            await self._maybe_auto_approve_oneshot(event)

    async def _maybe_auto_approve_oneshot(self, event: EventRecord) -> None:
        """Auto-approve any approval request on a ``TELEMETRY`` one-shot session.

        A one-shot has no user to click approve; leaving a request pending
        would hang the turn forever — in particular the file-hand-off Read
        call pane-injected transports need (CONTRACT-NL fix-nl-input).
        Generic: dispatches on ``session.source``, never on backend id, so it
        covers whichever plugin/transport a one-shot happens to be configured
        with, via the same ``approve()`` entry point the UI uses.
        """
        session = self.storage.get_session(event.session_id)
        if session is None or session.source != SessionSource.TELEMETRY:
            return
        metadata = event.metadata if isinstance(event.metadata, dict) else {}
        approval_id = metadata.get("approval_id")
        with suppress(Exception):
            await self.approve(
                event.session_id,
                SessionApprovalRequest(
                    decision="approve",
                    approval_id=approval_id if isinstance(approval_id, str) else None,
                ),
            )

    def _derive_telemetry_from_event(self, event: EventRecord) -> None:
        """Feed the telemetry ingester from the single event chokepoint.

        Errors are swallowed inside the ingester's ``derive_from_*`` methods, so
        a telemetry hiccup never affects event delivery.
        """
        ingester = self.telemetry_ingester
        if ingester is None:
            return
        session = self.storage.get_session(event.session_id)
        if session is None:
            return
        if session.id not in self._telemetry_created_seen:
            self._telemetry_created_seen.add(session.id)
            ingester.derive_from_session_created(session)
        ingester.derive_from_event(session, event)

    def _publish_session_state(self, session_id: str) -> None:
        # Streaming hot path: mark the session dirty and let the debounced
        # flusher emit the session_state / session_list broadcasts. A fast
        # token stream would otherwise re-serialize every session on every
        # event. Lifecycle changes call ``broadcast_session_list``
        # directly when they need an immediate update.
        self._dirty_session_states.add(session_id)
        self._session_list_dirty = True
        self._broadcast_wake.set()

    def publish_session_state_only(self, session_id: str) -> None:
        """Publish one session's state without republishing the session list, for
        a change only that session's own view shows."""
        self._dirty_session_states.add(session_id)
        self._broadcast_wake.set()

    def wake_session_flusher(self) -> None:
        self._broadcast_wake.set()

    def session_list_envelope(self) -> SessionEnvelope:
        """The ``session_list_update`` frame: live sessions plus history counters.

        Exited, unpinned sessions are left out so the frame stays proportional
        to live work; clients page history from ``/api/sessions/history`` and
        revalidate it when ``history_revision`` changes.
        """
        with debug_timer(log, "session_list_envelope"):
            sessions = [
                item.model_dump(mode="json")
                for item in self.storage.list_live_sessions()
            ]
            history_count = self.storage.count_history_sessions()
        return SessionEnvelope(
            type="session_list_update",
            payload={
                "sessions": sessions,
                "scope": "live",
                "history_count": history_count,
                "history_revision": self.history_revision(history_count),
            },
        )

    def history_revision(self, history_count: int) -> str:
        return f"{self._history_epoch}.{self._history_mutations}.{history_count}"

    async def broadcast_session_list(self) -> None:
        """Publish the session list after a mutation that may touch history rows."""
        self._history_mutations += 1
        self.asks.mark_watched_dirty()
        await self.broadcast.publish(self.session_list_envelope())

    async def _broadcast_session_state(self, session_id: str) -> None:
        session = self.storage.get_session(session_id)
        if session is None:
            # Deleted between being marked dirty and this flush; the
            # delete already broadcast a fresh list, so there's nothing to
            # publish for it.
            return
        await self.broadcast.publish(
            SessionEnvelope(
                type="session_state",
                payload={"session": session.model_dump(mode="json")},
            ),
            session_id=session_id,
        )

    def mark_telemetry_dirty(self) -> None:
        """Signal that telemetry facts changed; debounce-publishes ``telemetry_update``.

        Called by whatever writes telemetry facts (the ingester's drain loop
        wires this up) so the Telemetry page can refetch instead of polling.
        The payload carries no data — every telemetry endpoint re-derives its
        own view from the store on refetch.
        """
        self._telemetry_dirty.set()

    async def _telemetry_broadcast_loop(self) -> None:
        while True:
            await self._telemetry_dirty.wait()
            await asyncio.sleep(TELEMETRY_BROADCAST_DEBOUNCE_SECONDS)
            self._telemetry_dirty.clear()
            await self.broadcast.publish(
                SessionEnvelope(type="telemetry_update", payload={})
            )

    async def _run_telemetry_backfill(self) -> None:
        ingester = self.telemetry_ingester
        if ingester is None:
            return
        try:
            await ingester.backfill()
            self.mark_telemetry_dirty()
        except Exception:
            log.debug("telemetry backfill failed", exc_info=True)

    async def _telemetry_maintenance_loop(self) -> None:
        """Prune expired facts/rollups + tick the NL digest on a slow cadence.

        Both run off this one runtime-owned periodic task (not the
        ``Scheduler``, which fires each schedule exactly once and can't
        recur) — CONTRACT-NL.md §4.
        """
        interval_seconds = TELEMETRY_MAINTENANCE_INTERVAL_SECONDS
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                now = datetime.now(UTC)
                facts_before = now - timedelta(
                    days=self.settings.telemetry_retention_days
                )
                rollups_before = subtract_calendar_months(
                    now, self.settings.telemetry_rollup_retention_months
                )
                self.storage.telemetry.prune(
                    facts_before=facts_before, rollups_before=rollups_before
                )
                self.storage.telemetry.prune_instance_snapshots(
                    rollups_before=rollups_before
                )
            except Exception:
                log.debug("telemetry prune failed", exc_info=True)
            try:
                # A daily instance-health point when due (idempotent, gated to
                # on/after 00:05 host-local except the first-ever point).
                wrote = await asyncio.to_thread(
                    instance_service.record_instance_daily_if_due,
                    self.storage,
                    self.settings,
                    generation=self.storage.telemetry.instance_snapshot_generation(),
                )
                if wrote:
                    self.mark_telemetry_dirty()
            except Exception:
                log.debug("instance daily point tick failed", exc_info=True)
            try:
                await self.maybe_generate_nl_digest()
            except Exception:
                log.debug("telemetry NL digest tick failed", exc_info=True)

    async def _bootstrap_instance_snapshot(self, generation: int) -> None:
        """Compute the initial current snapshot + a due daily point, off boot."""
        try:
            wrote = await asyncio.to_thread(self._bootstrap_instance_sync, generation)
            if wrote:
                self.mark_telemetry_dirty()
        except Exception:
            log.debug("instance snapshot bootstrap failed", exc_info=True)

    def _bootstrap_instance_sync(self, generation: int) -> bool:
        snapshot = instance_service.compute_current_snapshot(
            self.storage, self.settings, generation=generation
        )
        return instance_service.record_instance_daily_if_due(
            self.storage, self.settings, snapshot=snapshot, generation=generation
        )

    def schedule_instance_refresh(self, *, generation: int | None = None) -> None:
        """Recompute the current instance snapshot in the background (deduped).

        Called when a ``GET /api/telemetry/instance`` serves a ≥5-minute-old
        cache, so the multi-second walk runs off the request path. A no-op when
        telemetry is disabled or a refresh is already in flight.
        """
        if self.telemetry_ingester is None:
            return
        if (
            self._instance_refresh_task is not None
            and not self._instance_refresh_task.done()
        ):
            return
        if generation is None:
            generation = self.storage.telemetry.instance_snapshot_generation()
        self._instance_refresh_task = asyncio.create_task(
            self._refresh_instance_snapshot(generation), name="instance-refresh"
        )

    async def _refresh_instance_snapshot(self, generation: int) -> None:
        try:
            await asyncio.to_thread(
                instance_service.compute_current_snapshot,
                self.storage,
                self.settings,
                generation=generation,
            )
            self.mark_telemetry_dirty()
        except Exception:
            log.debug("instance snapshot refresh failed", exc_info=True)

    async def maybe_generate_nl_digest(self) -> NLInsight | None:
        """Generate + persist a fresh NL-insight digest if one is due.

        Due means ``telemetry_nl.enabled`` and the stored digest (if any) is
        older than ``telemetry_nl.interval_hours`` — a age-check on the
        existing maintenance tick, not a new recurring primitive (CONTRACT-NL
        §4). A corrupt stored row is treated as absent rather than blocking
        generation. Returns the fresh digest (also persisted) or ``None`` when
        skipped/disabled/generation failed.

        Routes through the same single-flight launcher as the on-demand POST so a
        cadence tick and a manual regenerate share one guard, then awaits the run
        to completion (the cadence is synchronous by contract; only the POST is
        non-blocking) and returns the persisted digest.
        """
        config = self.settings.telemetry_nl
        if not config.enabled:
            return None
        stored_json = self.storage.telemetry.get_nl_insight()
        if stored_json is not None:
            with suppress(Exception):
                existing = NLInsight.model_validate_json(stored_json)
                age = datetime.now(UTC) - existing.generated_at
                if age < timedelta(hours=config.interval_hours):
                    return None
        await self.start_nl_digest_generation()
        task = self._nl_generation_task
        if task is not None:
            with suppress(Exception):
                await task
        latest = self.storage.telemetry.get_nl_insight()
        if latest is None:
            return None
        with suppress(Exception):
            return NLInsight.model_validate_json(latest)
        return None

    async def generate_nl_digest(
        self, rng: TelemetryRange | None = None, flt: TelemetryFilter | None = None
    ) -> NLInsight | None:
        """Generate (and persist) an NL-insight digest now, regardless of cadence.

        Defaults to the unfiltered trailing-7-day range (the weekly digest's
        scope); an explicit ``rng``/``flt`` is how the on-demand
        ``POST /api/telemetry/nl-insight`` endpoint generates over the
        caller's active range/filters instead.
        """
        resolved_rng = rng or resolve_preset_range("7d", host_tz_name())
        resolved_flt = flt or TelemetryFilter()
        try:
            request = build_nl_request(
                self.storage, self.settings, resolved_rng, resolved_flt
            )
        except Exception:
            # Assembling the payload must never surface as a 500 — the endpoint
            # maps a None digest to a graceful opt-in/empty state, not an error.
            log.debug("failed to assemble NL-insight request", exc_info=True)
            return None
        summarizer = CodingAgentSummarizer(self, self.settings)
        insight = await summarizer.summarize(request)
        if insight is not None:
            insight.instance_bullets = await self._generate_instance_bullets(summarizer)
            self.storage.telemetry.set_nl_insight(insight.model_dump_json())
            self.mark_telemetry_dirty()
        return insight

    async def start_nl_digest_generation(
        self, rng: TelemetryRange | None = None, flt: TelemetryFilter | None = None
    ) -> NLGenerationTrigger:
        """Single-flight launcher for a detached NL-digest regeneration.

        The in-process ``_nl_active`` flag is the guard, set here with an
        await-free check-and-set (the runtime is single-threaded on one event
        loop). When a run is already active a matching trigger coalesces and a
        divergent one is rejected-with-reason (never a silent wrong-range write) —
        both echo the active run's descriptor. Otherwise it claims the flag, writes
        the ``generating`` marker (derived state, for the GET + restart), schedules
        the tracked run, and emits the start signal. Returns immediately; the run
        settles the marker and emits the settle signal from its own ``finally``.
        """
        resolved_rng = rng or resolve_preset_range("7d", host_tz_name())
        resolved_flt = flt or TelemetryFilter()
        active = self._nl_active
        if active is not None:
            coalesced = active.range == resolved_rng and active.filters == resolved_flt
            return NLGenerationTrigger(
                status=self._nl_status_generating(active),
                coalesced=coalesced,
                requested_range_differs=not coalesced,
            )
        # --- await-free critical section: claim the flag before the first await ---
        active = _NLActiveRun(
            generation_id=secrets.token_hex(16),
            range=resolved_rng,
            filters=resolved_flt,
            requested_at=datetime.now(UTC),
        )
        self._nl_active = active
        status = self._nl_status_generating(active)
        self.storage.telemetry.set_nl_insight_status(status.model_dump_json())
        self._nl_generation_task = asyncio.create_task(
            self._run_nl_generation(active), name="nl-generation"
        )
        # --- end critical section; publishing after the flag is set is race-free ---
        await self._publish_nl_status(status)
        return NLGenerationTrigger(status=status, started=True)

    def _nl_status_generating(self, active: _NLActiveRun) -> NLGenerationStatus:
        return NLGenerationStatus(
            status=NLGenerationState.GENERATING,
            generation_id=active.generation_id,
            requested_at=active.requested_at,
            range=active.range,
            filters=active.filters,
        )

    async def _run_nl_generation(self, active: _NLActiveRun) -> None:
        """Run one regeneration, then settle the marker + emit the settle signal.

        ``generate_nl_digest`` persists the digest on success; here we only own
        the lifecycle (flag + marker + WebSocket). The settle is generation-id
        guarded so a delete/supersede that replaced the marker turns a late finish
        into a no-op.
        """
        error: str | None = None
        try:
            insight = await self.generate_nl_digest(active.range, active.filters)
            if insight is None:
                error = "generation failed or timed out"
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("NL-insight generation task failed", exc_info=True)
            error = "generation failed or timed out"
        finally:
            if self._nl_active is active:
                self._nl_active = None
            settled = self._settle_nl_status(active, error)
            if settled is not None:
                await self._publish_nl_status(settled)

    def _settle_nl_status(
        self, active: _NLActiveRun, error: str | None
    ) -> NLGenerationStatus | None:
        """Write the terminal marker (idle/failed) iff it still owns the marker."""
        stored = self.storage.telemetry.get_nl_insight_status()
        if stored is None:
            # Cleared out from under us (delete raced) — nothing to settle.
            return None
        with suppress(Exception):
            current = NLGenerationStatus.model_validate_json(stored)
            if (
                current.generation_id is not None
                and current.generation_id != active.generation_id
            ):
                # A delete/supersede replaced the marker (generation-id guard).
                return None
        if error is None:
            settled = NLGenerationStatus.idle()
        else:
            settled = NLGenerationStatus(
                status=NLGenerationState.FAILED,
                generation_id=active.generation_id,
                requested_at=active.requested_at,
                range=active.range,
                filters=active.filters,
                error=error,
                settled_at=datetime.now(UTC),
            )
        self.storage.telemetry.set_nl_insight_status(settled.model_dump_json())
        return settled

    async def cancel_nl_generation(self) -> None:
        """Cancel + await the active regeneration task (used by the delete path).

        Cross-thread-safe by construction: the cancel runs on the event loop (not
        inside ``delete_all``'s worker thread, which cannot cancel a task). The
        task's id-guarded settle runs during the awaited cancellation; the caller
        then clears the marker, so no stale status is stranded.
        """
        task = self._nl_generation_task
        if task is None or task.done():
            return
        await cancel_and_wait(task)
        # Only null what we actually cancelled: DELETE and POST are not
        # serialized, so a POST can claim a fresh run during the ``await`` above.
        # Identity-guarding the clears keeps that new run tracked (rather than
        # clobbering it into an untracked, off-single-flight run) while still
        # clearing the flag for a task cancelled before its body — and thus its
        # ``finally`` — ever ran.
        if self._nl_generation_task is task:
            self._nl_generation_task = None
            self._nl_active = None

    def nl_generation_status(self) -> NLGenerationStatus:
        """The current regeneration status marker (``idle`` when absent/corrupt)."""
        stored = self.storage.telemetry.get_nl_insight_status()
        if stored is None:
            return NLGenerationStatus.idle()
        try:
            return NLGenerationStatus.model_validate_json(stored)
        except Exception:
            return NLGenerationStatus.idle()

    def _reconcile_nl_status(self) -> None:
        """Settle a stale ``generating`` marker left by a dead process (FR-7).

        A persisted ``generating`` marker at boot is stale by definition — the
        task that owned it is gone. Must run during ``start()`` before the
        maintenance task and before the app serves POSTs, so it never clobbers a
        freshly-started run.
        """
        stored = self.storage.telemetry.get_nl_insight_status()
        if stored is None:
            return
        try:
            current = NLGenerationStatus.model_validate_json(stored)
        except Exception:
            self.storage.telemetry.set_nl_insight_status(
                NLGenerationStatus.idle().model_dump_json()
            )
            return
        if current.status != NLGenerationState.GENERATING:
            return
        reconciled = NLGenerationStatus(
            status=NLGenerationState.FAILED,
            generation_id=current.generation_id,
            requested_at=current.requested_at,
            range=current.range,
            filters=current.filters,
            error="interrupted by restart",
            settled_at=datetime.now(UTC),
        )
        self.storage.telemetry.set_nl_insight_status(reconciled.model_dump_json())

    async def _publish_nl_status(self, status: NLGenerationStatus) -> None:
        """Push the NL regeneration status to all clients (start + settle).

        A dedicated, un-debounced frame (distinct from ``telemetry_update``, which
        only fires on completion and is debounced) so a *start* transition reaches
        every tab promptly.
        """
        await self.broadcast.publish(
            SessionEnvelope(
                type="nl_insight_status", payload=status.model_dump(mode="json")
            )
        )

    async def _generate_instance_bullets(
        self, summarizer: "CodingAgentSummarizer"
    ) -> list[NLInstanceBullet]:
        """Server-rendered instance bullets via the prose-free instance call.

        Best-effort: an unavailable snapshot or a failed selection yields no
        bullets rather than an ungrounded claim.
        """
        try:
            result = await asyncio.to_thread(
                instance_service.build_instance,
                self.storage,
                self.settings,
                generation=self.storage.telemetry.instance_snapshot_generation(),
            )
            if result.snapshot.data_quality == InstanceDataQuality.UNAVAILABLE:
                return []
            aggregate = build_instance_nl_aggregate(result.snapshot, result.insights)
            return await summarizer.summarize_instance(aggregate)
        except Exception:
            log.debug("instance NL bullet generation failed", exc_info=True)
            return []

    async def _session_broadcast_loop(self) -> None:
        while True:
            await self._broadcast_wake.wait()
            await asyncio.sleep(SESSION_BROADCAST_DEBOUNCE_SECONDS)
            # Clear before draining so any event arriving during the
            # broadcast below re-arms the flusher rather than being lost.
            self._broadcast_wake.clear()
            dirty_ids = self._dirty_session_states
            self._dirty_session_states = set()
            list_dirty = self._session_list_dirty
            self._session_list_dirty = False
            for session_id in dirty_ids:
                await self._broadcast_session_state(session_id)
            await self.questions.flush(dirty_ids)
            await self.asks.flush(dirty_ids)
            if list_dirty:
                # Streaming churn only moves live rows; a session crossing
                # into or out of history changes history_count instead.
                await self.broadcast.publish(self.session_list_envelope())
            self.held.drain(dirty_ids)

    def _append_structured_log(self, session_id: str, event: EventRecord) -> None:
        if not self.settings.write_structured_log:
            return
        with debug_timer(log, "_append_structured_log", session=session_id):
            entry = self._structured_log_handles.get(session_id)
            if entry is None:
                session = self.get_session(session_id)
                handle = Path(session.structured_log_path).open("a", encoding="utf-8")
                entry = _StructuredLogHandle(handle=handle)
                self._structured_log_handles[session_id] = entry
            entry.handle.write(json.dumps(event.model_dump(mode="json")) + "\n")
            entry.pending += 1
            if entry.pending >= STRUCTURED_LOG_FLUSH_EVERY:
                entry.handle.flush()
                entry.pending = 0

    def _close_structured_log(self, session_id: str) -> None:
        if not self.settings.write_structured_log:
            return
        entry = self._structured_log_handles.pop(session_id, None)
        if entry is not None:
            with suppress(Exception):
                entry.handle.close()

    def _generate_session_id(self, backend: str) -> str:
        token = secrets.token_hex(4)
        prefix = SAFE_NAME.sub("-", backend)
        return f"{prefix}-{token}"

    def _session_dir(self, session_id: str) -> Path:
        path = self.settings.sessions_dir / session_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _require_pane_folder(
        launch_target: SshLaunchTargetConfig | None, cwd: str | None
    ) -> None:
        """Refuse a local pane launch into a missing folder, where tmux would
        silently start the pane in $HOME."""
        if launch_target is None and cwd is not None and not local_dir_exists(cwd):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"working folder does not exist: {cwd}",
            )

    def _command_for_backend(
        self,
        backend: str,
        args: list[str],
        launch_target: SshLaunchTargetConfig | None = None,
        cwd: str | None = None,
        *,
        allocate_tty: bool = False,
        session_id: str | None = None,
        launch_env: dict[str, str] | None = None,
    ) -> list[str]:
        plugin = self.registry.get(backend)
        extra_env = self._agent_process_env(
            backend,
            dict(launch_env or {}),
            session_id=session_id,
            launch_target=launch_target,
        )
        self._require_pane_folder(launch_target, cwd)
        if launch_target is None:
            executable = (
                self.settings.plugin_config(backend).local_bin
                or plugin.capabilities.cli_binary
            )
            if executable is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"backend {backend} has no CLI binary configured",
                )
            if extra_env:
                # ``env KEY=VAL ... cmd`` is portable across macOS/Linux and
                # lets tmux's pane shell exec the CLI with the env vars set.
                env_prefix = [
                    "env",
                    *(f"{k}={v}" for k, v in sorted(extra_env.items())),
                ]
                return [*env_prefix, executable, *args]
            return [executable, *args]
        executable = plugin.remote_executable(launch_target)
        if not executable:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"backend {backend} has no remote binary configured",
            )
        return list(
            launch_target.build_remote_exec_args(
                [executable, *args],
                cwd or launch_target.default_cwd,
                allocate_tty=allocate_tty,
                extra_env=extra_env,
            )
        )

    def _infer_backend(self, target: str) -> str:
        lowered = target.lower()
        for plugin in self.registry.all():
            for alias in plugin.capabilities.target_aliases:
                if alias and alias.lower() in lowered:
                    return plugin.id
        return self.settings.default_backend

    def _start_context_usage_source(self, session: SessionRecord) -> None:
        if session.status in {SessionStatus.EXITED, SessionStatus.ERROR}:
            # A source started for a terminal session would poll until delete.
            return
        transport = self._transports.get(session.transport)
        if transport is None or transport.is_structured:
            return
        plugin = self.registry.plugin_for(session)
        source = plugin.create_context_usage_source(session, self)
        if source is None:
            return
        old = self._context_usage_sources.pop(session.id, None)
        if old is not None:
            old.cancel()
        self._context_usage_sources[session.id] = asyncio.create_task(
            source.run(), name=f"ctx-usage-{session.id}"
        )

    async def _cancel_context_usage_source(self, session_id: str) -> None:
        task = self._context_usage_sources.pop(session_id, None)
        if task is not None:
            await cancel_and_wait(task)

    def _ensure_monitor(self, session_id: str) -> None:
        if session_id in self.monitor_tasks:
            return
        session = self.get_session(session_id)
        if not self.registry.plugin_for(session).capabilities.live_terminal:
            return
        if session_id not in self.file_offsets:
            # A missing offset means this process has never ingested this raw
            # log — typically a boot-time restore. The prior run already
            # persisted its events, so resume from the current end instead of
            # replaying (and synchronously re-normalizing) the whole backlog,
            # which blocks the event loop and stalls startup.
            self.file_offsets[session_id] = _raw_log_end_offset(
                Path(session.raw_log_path)
            )
        self.monitor_tasks[session_id] = asyncio.create_task(
            self._monitor_session(session_id)
        )

    async def _monitor_session(self, session_id: str) -> None:
        ingest_interval = self.settings.stream_poll_interval
        ticks_per_refresh = max(
            1, round(self.settings.state_poll_interval / ingest_interval)
        )
        try:
            tick = 0
            while True:
                await self._ingest_raw_output(session_id)
                # Ingest the cheap (threaded) output read every tick, but
                # only run the subprocess-spawning liveness refresh every
                # Nth tick. tick 0 refreshes immediately so a pane that's
                # already dead is caught on the first pass.
                if tick % ticks_per_refresh == 0:
                    await self._refresh_state(session_id)
                tick += 1
                await asyncio.sleep(ingest_interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(
                "tmux session monitor failed", extra={"session_id": session_id}
            )
            await self._record_system_event(
                session_id, "Session monitor failed", status=SessionStatus.ERROR
            )

    async def _emit_adapter_event(
        self,
        session_id: str,
        kind: EventKind,
        text: str,
        metadata: dict[str, Any],
        status: SessionStatus | None,
    ) -> None:
        """``status=None`` keeps the session's status as stored at insert time."""
        text, waited = await self._capture(session_id, kind, text, metadata)
        if waited:
            # The session can have been deleted, or have exited, meanwhile.
            if (session := self.storage.get_session(session_id)) is None:
                self.attachments.discard(session_id)
                return
            if session.status == SessionStatus.EXITED:
                status = None
        status, awaiting = self.questions.settle_idle(
            session_id, status, metadata.get("tool_use_id")
        )
        if awaiting:
            metadata[AWAITING_ANSWER_KEY] = True
        event = EventRecord(
            session_id=session_id,
            ts=datetime.now(UTC),
            kind=kind,
            text=text,
            metadata=(
                {**metadata, "status": status}
                if status is not None
                else {k: v for k, v in metadata.items() if k != "status"}
            ),
            sequence=self.storage.next_sequence(session_id),
        )
        service = self.notifications
        deliveries: list[tuple[str, str, str]] = []
        if service is not None and service.has_targets():
            session = self.storage.get_session(session_id)
            intent = intent_from_event(
                event, session_title=session.title if session is not None else None
            )
            # Filter by per-signal switch and active-session presence before any
            # outbox row is created; the source event is still persisted below.
            if (
                intent is not None
                and self._notification_suppression_reason(intent) is None
            ):
                deliveries = service.delivery_rows(intent)
        if deliveries and service is not None:
            persisted = self.storage.append_event_with_notifications(event, deliveries)
            service.wake()
        else:
            persisted = self.storage.append_event(event)
        self._append_structured_log(session_id, persisted)
        await self._publish_event(persisted)
        self.item_streams.observe(persisted)

    async def _capture(
        self,
        session_id: str,
        kind: EventKind,
        text: str,
        metadata: dict[str, Any],
    ) -> tuple[str, bool]:
        """Take the pictures out of a new event and run the sinks of its transient
        ``capture_*`` keys. Returns the event's text, and whether a sink ran, so
        that the call may have waited."""
        text = self.tool_pictures.take(session_id, kind, text, metadata)
        origin = _capture_origin(metadata.pop("capture_origin", None))
        waited = False
        for key, sink in (
            ("capture_host_files", self._capture_host_files),
            ("capture_host_text", self._capture_host_text),
            ("capture_inline_blobs", self._capture_inline_blobs),
            ("capture_pictures", self._capture_pictures),
            ("capture_host_pictures", self._capture_host_pictures),
        ):
            raw = metadata.pop(key, None)
            if isinstance(raw, list) and raw:
                await sink(session_id, raw, metadata, origin)
                waited = True
        return text, waited

    async def clone_transcript(
        self,
        source_session_id: str,
        target_session_id: str,
        plan: ForkPlan | None = None,
    ) -> None:
        """Give a fork its source's events and attachments, or those ``plan``
        keeps. A fork whose files cannot all be copied still has its transcript."""
        preamble: list[EventRecord] = []
        if plan is not None:
            preamble = fork_notes.preamble(self.get_session(source_session_id), plan)
        # Before the copy leaves the loop, where the fork's agent may already be
        # saying things.
        last = self.storage.reserve_sequences(
            target_session_id, source_session_id, len(preamble) + 1
        )
        # The rows first: a file is saved before the event naming it is stored, so
        # the copy that follows misses none of theirs. Off the loop, as a long
        # conversation is thousands of rows.
        await asyncio.to_thread(
            self.storage.clone_events,
            source_session_id,
            target_session_id,
            None if plan is None else plan.sequences,
            preamble,
            last,
        )
        only: set[str] | None = None
        if plan is not None:
            events = await asyncio.to_thread(
                self.storage.list_events, target_session_id
            )
            if self.settings.write_structured_log:
                await asyncio.to_thread(
                    _write_structured_log,
                    self.get_session(target_session_id).structured_log_path,
                    events,
                )
            only = _attachment_ids(events)
        try:
            await asyncio.to_thread(
                self.attachments.copy_session,
                source_session_id,
                target_session_id,
                only,
            )
        except Exception:
            log.warning(
                "cannot copy the attachments of %s to %s",
                source_session_id,
                target_session_id,
                exc_info=True,
            )

    async def attachment_thumbnail(
        self, session_id: str, attachment_id: str, size: int
    ) -> Path | None:
        """An image attachment's thumbnail. Requests for one being written share
        the work."""
        if cached := self.attachments.cached_thumbnail(session_id, attachment_id, size):
            return cached
        key = (session_id, attachment_id, size)
        if (job := self._thumbnail_jobs.get(key)) is None:
            job = asyncio.create_task(
                run_picture_work(
                    self.attachments.thumbnail, session_id, attachment_id, size
                )
            )
            self._thumbnail_jobs[key] = job
            job.add_done_callback(lambda _: self._thumbnail_jobs.pop(key, None))
        return await asyncio.shield(job)

    async def _capture_pictures(
        self,
        session_id: str,
        pictures: list[Any],
        metadata: dict[str, Any],
        origin: AttachmentOrigin | None,
    ) -> None:
        """Save the pictures a tool result held as attachments of its event."""
        specs = await asyncio.to_thread(self.tool_pictures.save, session_id, pictures)
        append_attachments(metadata, specs)

    async def _capture_host_pictures(
        self,
        session_id: str,
        paths: list[Any],
        metadata: dict[str, Any],
        origin: AttachmentOrigin | None,
    ) -> None:
        """Save the picture files a tool opened, kept like those a result holds."""
        session = self.storage.get_session(session_id)
        # A remote session's paths are not this host's.
        if session is None or session.launch_target_id is not None:
            return
        files = self._iter_host_paths(
            self._session_base(session_id), paths, tag="capture_host_pictures"
        )
        specs = await asyncio.to_thread(
            self.tool_pictures.save_files, session_id, files
        )
        append_attachments(metadata, specs)

    async def _capture_host_files(
        self,
        session_id: str,
        paths: list[Any],
        metadata: dict[str, Any],
        origin: AttachmentOrigin | None,
    ) -> None:
        """Save host paths as pinned attachments on ``metadata["attachments"]``.

        A backend-neutral seam: any normalizer can tag an adapter event with
        host paths and have them surface in the Files browser.
        """
        specs = await asyncio.to_thread(
            self._persist_host_files,
            session_id,
            self._session_base(session_id),
            paths,
            origin,
        )
        append_attachments(metadata, specs)

    async def _capture_host_text(
        self,
        session_id: str,
        paths: list[Any],
        metadata: dict[str, Any],
        origin: AttachmentOrigin | None,
    ) -> None:
        """Save host paths whose content is meant to be read in place.

        Content within ``inline_capture_max_bytes`` lands on
        ``metadata["captured_text"]``; anything larger, binary, or unreadable
        becomes a pinned attachment instead.
        """
        texts, specs = await asyncio.to_thread(
            self._read_host_text,
            session_id,
            self._session_base(session_id),
            paths,
            origin,
        )
        if texts:
            metadata.setdefault("captured_text", []).extend(texts)
        append_attachments(metadata, specs)

    async def _capture_inline_blobs(
        self,
        session_id: str,
        blobs: list[Any],
        metadata: dict[str, Any],
        origin: AttachmentOrigin | None,
    ) -> None:
        """Save text a normalizer already holds as pinned attachments, listing
        their ids on ``metadata["inline_attachment_ids"]`` so a consumer can
        tell them from a separately captured report."""
        specs = await asyncio.to_thread(
            self._persist_inline_blobs, session_id, blobs, origin
        )
        if not specs:
            return
        append_attachments(metadata, specs)
        ids = metadata.setdefault("inline_attachment_ids", [])
        ids.extend(spec.id for spec in specs)

    def _session_base(self, session_id: str) -> str | None:
        session = self.storage.get_session(session_id)
        return session.worktree_path or session.cwd if session else None

    def _iter_host_paths(
        self, base: str | None, raw_paths: list[Any], *, tag: str
    ) -> Iterator[Path]:
        """Yield each existing, deduped host path within the upload limit.
        Blocking; run off the event loop."""
        max_bytes = self.settings.max_upload_bytes
        base_dir = Path(base).expanduser() if base else None
        seen: set[str] = set()
        for raw in raw_paths:
            if not isinstance(raw, str) or not raw:
                continue
            path = Path(raw).expanduser()
            if not path.is_absolute() and base_dir is not None:
                path = base_dir / path
            try:
                path = path.resolve()
            except OSError:
                log.warning("%s: cannot resolve %r", tag, raw)
                continue
            if str(path) in seen:
                continue
            seen.add(str(path))
            try:
                if not path.is_file():
                    log.warning("%s: not a file: %s", tag, path)
                    continue
                if path.stat().st_size > max_bytes:
                    log.warning("%s: %s exceeds %d byte limit", tag, path, max_bytes)
                    continue
            except OSError:
                log.warning("%s: cannot stat %s", tag, path, exc_info=True)
                continue
            yield path

    def _save_pinned(
        self,
        session_id: str,
        *,
        data: bytes,
        filename: str,
        mime: str | None,
        origin: AttachmentOrigin | None,
    ) -> AttachmentSpec:
        spec = self.attachments.save(
            session_id, data=data, filename=filename, content_type=mime, origin=origin
        )
        try:
            self.attachments.mark_pinned(session_id, [spec.id])
        except BaseException:
            self._delete_attachments(session_id, [spec])
            raise
        return spec

    def _persist_host_files(
        self,
        session_id: str,
        base: str | None,
        raw_paths: list[Any],
        origin: AttachmentOrigin | None,
    ) -> list[AttachmentSpec]:
        out: list[AttachmentSpec] = []
        for path in self._iter_host_paths(base, raw_paths, tag="send_user_file"):
            try:
                data = path.read_bytes()
            except OSError:
                log.warning("send_user_file: cannot read %s", path, exc_info=True)
                continue
            out.append(
                self._save_pinned(
                    session_id,
                    data=data,
                    filename=path.name,
                    mime=mimetypes.guess_type(path.name)[0],
                    origin=origin,
                )
            )
        return out

    def _read_host_text(
        self,
        session_id: str,
        base: str | None,
        raw_paths: list[Any],
        origin: AttachmentOrigin | None,
    ) -> tuple[list[str], list[AttachmentSpec]]:
        """Split host paths into text small enough to inline and blobs that must
        be attached. Blocking; run off the event loop."""
        limit = self.settings.inline_capture_max_bytes
        texts: list[str] = []
        specs: list[AttachmentSpec] = []
        for path in self._iter_host_paths(base, raw_paths, tag="capture_host_text"):
            try:
                content, truncated, binary = read_text_prefix(path, limit)
                if content is not None and not truncated and not binary:
                    texts.append(content)
                    continue
                data = path.read_bytes()
            except OSError:
                log.warning("capture_host_text: cannot read %s", path, exc_info=True)
                continue
            specs.append(
                self._save_pinned(
                    session_id,
                    data=data,
                    filename=path.name,
                    mime=mimetypes.guess_type(path.name)[0],
                    origin=origin,
                )
            )
        return texts, specs

    def _persist_inline_blobs(
        self,
        session_id: str,
        entries: list[Any],
        origin: AttachmentOrigin | None,
    ) -> list[AttachmentSpec]:
        """Save each in-memory blob (UTF-8 ``text`` or ``base64`` bytes) as a
        pinned attachment, skipping malformed or oversized entries. Blocking;
        run off the event loop."""
        max_bytes = self.settings.max_upload_bytes
        out: list[AttachmentSpec] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            filename = entry.get("filename")
            if not isinstance(filename, str) or not filename:
                continue
            data = _inline_blob_bytes(entry)
            if not data:
                continue
            if len(data) > max_bytes:
                log.warning(
                    "capture_inline_blobs: %s exceeds %d byte limit",
                    filename,
                    max_bytes,
                )
                continue
            mime = entry.get("mime")
            out.append(
                self._save_pinned(
                    session_id,
                    data=data,
                    filename=filename,
                    mime=mime if isinstance(mime, str) else None,
                    origin=origin,
                )
            )
        return out

    async def post_files(
        self, session_id: str, files: Sequence[PostedFile], caption: str | None
    ) -> list[AttachmentSpec]:
        """Keep ``files`` with the session and record them as sent files, in one
        event at this point of its conversation. A file that cannot be saved
        leaves the session as it was."""
        session = self.get_session(session_id)
        await self._settle_transcript(session)
        specs = await asyncio.to_thread(self._save_posted_files, session_id, files)
        item_id = f"posted-files-{uuid.uuid4().hex}"
        try:
            if self.storage.get_session(session_id) is None:
                self.attachments.discard(session_id)
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="session not found"
                )
            text, metadata = posted_files_event(
                item_id, [spec.filename for spec in specs], caption
            )
            append_attachments(metadata, specs)
            await self._emit_adapter_event(
                session_id, EventKind.TOOL_CALL, text, metadata, None
            )
        except BaseException:
            # A stored event keeps its files, even where publishing it failed.
            if not self.storage.events_by_metadata(session_id, "item_id", item_id):
                self._delete_attachments(session_id, specs)
            raise
        return specs

    async def _settle_transcript(self, session: SessionRecord) -> None:
        """``TransportAdapter.settle_transcript``, bounded: the caller stores its
        event either way."""
        try:
            await asyncio.wait_for(
                self.transport_for(session).settle_transcript(session),
                _SETTLE_TRANSCRIPT_TIMEOUT_SECONDS,
            )
        except Exception:
            log.warning("cannot settle the transcript of %s", session.id, exc_info=True)

    def _save_posted_files(
        self, session_id: str, files: Sequence[PostedFile]
    ) -> list[AttachmentSpec]:
        specs: list[AttachmentSpec] = []
        try:
            for file in files:
                specs.append(
                    self._save_pinned(
                        session_id,
                        data=file.content.read(),
                        filename=file.filename,
                        mime=file.content_type,
                        origin=None,
                    )
                )
        except BaseException:
            self._delete_attachments(session_id, specs)
            raise
        return specs

    def _delete_attachments(
        self, session_id: str, specs: Sequence[AttachmentSpec]
    ) -> None:
        for spec in specs:
            self.attachments.delete(session_id, spec.id)

    def handle_completion_source_init(
        self, session_id: str, payload: dict[str, Any]
    ) -> None:
        slash_commands = payload.get("slash_commands")
        if not isinstance(slash_commands, list):
            return
        commands = [
            command
            for command in slash_commands
            if isinstance(command, str) and command
        ]
        session = self.storage.get_session(session_id)
        if session is None:
            return
        state = dict(session.transport_state)
        if state.get("slash_commands") == commands:
            return
        state["slash_commands"] = commands
        self.storage.update_session(session_id, transport_state=state)
        self._completion_cache.pop((session_id, "/"), None)
        self._completion_cache_updated_at.pop((session_id, "/"), None)
        self._ensure_command_completion_refresh(session, trigger="/")

    async def _ingest_raw_output(self, session_id: str) -> None:
        session = self.get_session(session_id)
        raw_log_path = Path(session.raw_log_path)
        if not raw_log_path.exists():
            return
        offset = self.file_offsets.get(session_id, 0)
        # Read + normalize off the event loop: a large chunk (or slow
        # storage) would otherwise block every other task, including
        # uvicorn's bind during boot restore.
        new_offset, normalized = await asyncio.to_thread(
            _read_and_normalize,
            self.normalizer,
            session_id,
            raw_log_path,
            offset,
            self.storage.next_sequence(session_id),
        )
        self.file_offsets[session_id] = new_offset
        if normalized is None:
            return
        # Heuristic (non-structured) transports — the generic tmux pane — emit
        # raw terminal frames the UI never renders (it shows the live xterm, not
        # a transcript), so persisting them is pure DB bloat. Gate on the
        # transport capability, not a hardcoded id, per the dispatch-by-capability
        # rule. _ingest_raw_output only runs for raw-log transports today, but the
        # capability check keeps a future heuristic transport from regressing.
        is_heuristic = not self.transport_for(session).is_structured
        for event in normalized.events:
            if is_heuristic and event.kind in TMUX_CONTENT_KINDS:
                continue
            persisted = self.storage.append_event(event)
            self._append_structured_log(session_id, persisted)
            await self._publish_event(persisted)
        # Content events (agent_output / raw_terminal_chunk) were not persisted
        # but their two side-effects must still be applied: (1) bump
        # last_event_at, (2) advance the heuristic status. Use update_session
        # when the last event in the chunk was a content event — if a
        # non-content event came last, append_event already handled both.
        if (
            is_heuristic
            and normalized.events
            and normalized.events[-1].kind in TMUX_CONTENT_KINDS
        ):
            self.storage.update_session(
                session_id,
                last_event_at=normalized.events[-1].ts,
                status=normalized.status,
            )
            self._follow_presence(session_id, normalized.events[-1].ts)
            self._publish_session_state(session_id)

    async def _refresh_state(self, session_id: str) -> None:
        session = self.get_session(session_id)
        state = session.transport_state
        target = state.get("tmux_pane") or state.get("tmux_session") or session.id
        try:
            target_info = await self.tmux.describe_target(target)
        except TmuxError as exc:
            if session.status != SessionStatus.EXITED:
                log.warning(
                    "tmux target lost; marking session exited",
                    extra={
                        "session_id": session.id,
                        "target": target,
                        "error": str(exc),
                    },
                )
                await self._record_system_event(
                    session.id,
                    "Tmux target lost; session ended",
                    status=SessionStatus.EXITED,
                )
                self.storage.update_session(session.id, status=SessionStatus.EXITED)
            return
        new_state = {**state, "pid": target_info.pane_pid}
        if target_info.pane_dead and session.status != SessionStatus.EXITED:
            # Push an explicit event so the frontend can react
            # immediately (offer the Reconnect affordance) instead of
            # waiting for the next list-poll to discover the status
            # flip. ``/exit`` inside the agent flows through this path.
            log.info(
                "tmux pane reported dead",
                extra={"session_id": session.id, "target": target},
            )
            await self._record_system_event(
                session.id,
                "Session exited (tmux pane closed)",
                status=SessionStatus.EXITED,
            )
            self.storage.update_session(
                session.id,
                transport_state=new_state,
                status=SessionStatus.EXITED,
            )
            return
        self.storage.update_session(session.id, transport_state=new_state)
