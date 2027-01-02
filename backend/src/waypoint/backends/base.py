from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NamedTuple,
    Protocol,
    Self,
    runtime_checkable,
)

from pydantic import BaseModel

from waypoint.backends.capabilities import BackendCapabilities
from waypoint.backends.pictures import PictureSplit
from waypoint.backends.plugin_config import PluginConfig, PluginLaunchTargetConfig
from waypoint.questions import QuestionDecline, QuestionLiveness
from waypoint.schemas import (
    AccountProbeResult,
    CommandCompletion,
    EventRecord,
    ForkEnd,
    ForkFromCompaction,
    ForkFromMessage,
    ForkOptions,
    PendingAskAvailability,
    SessionContextUsage,
    SessionRecord,
)
from waypoint.transports.base import TransportAdapter

if TYPE_CHECKING:
    from fastapi import FastAPI

    from waypoint.backends.context_usage_source import ContextUsageSource
    from waypoint.launch_targets import SshLaunchTargetConfig
    from waypoint.runtime import SessionRuntime


def config_dir_for(
    capabilities: BackendCapabilities, launch_env: Mapping[str, str]
) -> str | None:
    """The session's override for the agent's config-dir env var, if any.

    The single resolver for "which config/account dir does this session use":
    an account profile sets the agent's ``config_dir_env_var``
    (``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME``) in ``launch_env``. Every
    per-session operation that touches on-disk agent state (transcript tailing,
    thread lookup/resume, rollout discovery, side-questions, plan-file
    detection) MUST resolve the dir through this — reading the process env or a
    hardcoded default instead makes the op operate on the wrong account's dir
    for a profile-scoped session (the failure mode behind PRs #241/#246).
    """
    key = capabilities.config_dir_env_var
    return launch_env.get(key) if key else None


class ConfigDirNotReadyError(Exception):
    """A profile's config dir isn't ready to launch/resume this agent headlessly.

    Raised by :meth:`ConfigDirValidating.ensure_config_dir_ready` with a terse,
    user-facing reason; the runtime maps it to a 400 before any launch or
    destructive switch step.
    """


class ConfigDirReadiness(BaseModel):
    """A non-raising verdict on whether an account profile's config dir is set up.

    ``ready`` is the same signal :class:`ConfigDirValidating` enforces at
    launch/switch, but reported instead of raised so ``accounts doctor`` can
    surface it alongside the other checks. ``reason`` is a terse, user-facing
    explanation when ``ready`` is ``False`` (``None`` when ready).
    """

    ready: bool
    reason: str | None = None


@runtime_checkable
class ConfigDirReadinessReporting(Protocol):
    """An agent that can report (without raising) whether a config dir is set up.

    The diagnostic sibling of :class:`ConfigDirValidating`. Every agent that owns
    a config-dir env var can implement this so ``accounts doctor`` reports a
    readiness verdict per profile — including codex, which deliberately does
    *not* implement :class:`ConfigDirValidating` (its app-server transport fails
    fast on an unset home rather than hanging, so it needs no launch/switch
    guard) but still benefits from a doctor readiness line based on ``auth.json``
    presence.
    """

    def config_dir_readiness(self, config_dir: str) -> ConfigDirReadiness:
        """Report whether launching/resuming under ``config_dir`` is set up,
        without raising."""
        ...


@runtime_checkable
class ConfigDirValidating(Protocol):
    """An agent that can pre-flight an account profile's config dir.

    Pointing an agent's ``config_dir_env_var`` (``CLAUDE_CONFIG_DIR`` /
    ``CODEX_HOME``) at a dir the CLI treats as first-run can strand a session on
    an interactive setup prompt it can never dismiss headlessly — the claude TUI
    onboarding wizard (theme/login) is the motivating case: a profile aimed at a
    config dir whose ``.claude.json`` has not completed onboarding relaunches
    into the wizard and the tmux/tty-driven turn hangs forever. Codex's default
    app-server transport has no such prompt (an unset home fails fast), so it
    simply does not implement this.

    The runtime narrows to this protocol (``isinstance``) when resolving a
    profile's config-dir env for a *local* launch or switch, and rejects up
    front rather than launching into a hang. An implementer typically also
    implements :class:`ConfigDirReadinessReporting` and defines
    ``ensure_config_dir_ready`` in terms of it (compute the verdict once, raise
    when not ready).
    """

    def ensure_config_dir_ready(self, config_dir: str) -> None:
        """Raise :class:`ConfigDirNotReadyError` if launching or resuming under
        ``config_dir`` would block on an interactive first-run prompt this agent
        cannot clear headlessly; return ``None`` when the dir is ready."""
        ...


@runtime_checkable
class StaticAccountIdentifying(Protocol):
    """An agent that can identify a profile's account from static config, no probe.

    Some profiles authenticate via a static credential rather than an OAuth
    login — a claude profile that sets ``ANTHROPIC_AUTH_TOKEN`` /
    ``ANTHROPIC_API_KEY`` (typically against a custom ``ANTHROPIC_BASE_URL``),
    either in its config dir's ``settings.json`` ``env`` block or in the session's
    configured launch env, is the motivating case. No OAuth credential file exists
    for such a profile, so the live rate-limit probe cannot verify it and a switch
    onto it is wrongly rejected. This hook derives a stable account identity from
    the credential wherever it is configured; returning ``None`` means "not a
    static-auth profile" so the caller falls back to the live probe.
    """

    def static_account_identity(
        self, config_dir: str | None, env: Mapping[str, str]
    ) -> AccountProbeResult | None:
        """Identify the account this profile authenticates as from a static
        credential in ``config_dir`` or the configured ``env``, or ``None`` when
        it uses none (fall back to a probe). ``env`` is the session's configured
        launch env — never the ambient process env — so a stray host key cannot
        misidentify an OAuth profile."""
        ...


@runtime_checkable
class FreshThreadRestarting(Protocol):
    """An agent that can replace an unpersisted native thread after a switch."""

    async def restart_unpersisted_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Start a fresh native thread for an already-persisted session row."""
        ...


class ThreadCheckError(RuntimeError):
    """Whether another thread continues one cannot be told."""


class ContinuingThread(NamedTuple):
    """A thread that continues another's history."""

    # The agent's native id for it.
    thread_id: str
    # Lists of threads to import leave an archived one out.
    archived: bool


@runtime_checkable
class ThreadContinuations(Protocol):
    """An agent whose threads can continue one another's history, so that
    deleting one can leave another unable to resume."""

    async def continuing_threads(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None,
        account_profile_id: str | None,
    ) -> list[ContinuingThread]:
        """The threads that continue ``thread_id``, looked for where
        ``delete_thread`` deletes it. Raises ``ThreadCheckError`` when that
        cannot be told."""
        ...


@runtime_checkable
class QuestionLifecycle(Protocol):
    """An agent that reports the liveness of its open AskUserQuestion requests
    and can decline one.

    Without it the runtime closes the session's open questions and rejects
    cancels.
    """

    # True when the agent's turn blocks on an open question; a session waiting
    # on one is never ``awaiting_answer``.
    question_parks_turn: bool

    def question_liveness(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        tool_use_ids: list[str],
    ) -> dict[str, QuestionLiveness]:
        """Classify each durable open question. ``CLOSED`` means the provider has
        definitively ended the request; the runtime then records a closure."""
        ...

    async def decline_question(
        self, runtime: "SessionRuntime", session: SessionRecord, tool_use_id: str
    ) -> QuestionDecline:
        """Decline exactly ``tool_use_id`` with the provider. The runtime records
        the outcome and serializes this against answers."""
        ...


class PendingPlanApproval(BaseModel):
    """A plan awaiting the human's decision, as reported by a
    ``PlanApprovalLifecycle`` agent."""

    plan_id: str
    text: str
    decisions: list[str]
    supports_note: bool
    availability: PendingAskAvailability
    created_at: datetime
    sequence: int


@runtime_checkable
class PlanApprovalLifecycle(Protocol):
    """An agent that decides plans through ``approve_plan``. The pending-asks feed
    asks it which plan, if any, awaits the human."""

    def pending_plan_approval(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> PendingPlanApproval | None:
        """The plan awaiting a decision, or ``None``. Check cheap gates (the
        session's mode) before querying events."""
        ...

    def affects_plan_approval(self, event: EventRecord) -> bool:
        """Whether ``event`` can change the session's pending plan (a plan item
        or a recorded decision). Pure; runs for every event of a tracked session."""
        ...


@runtime_checkable
class ContextUsageRebasing(Protocol):
    """An agent that can recompute a stored context snapshot's window in place.

    Used when only the context-window *denominator* changes — a model swap or a
    transport switch — so the runtime can refresh it without waiting for a new
    provider message or replaying history. Pure and data-only: it reads the
    session's durable ``model`` (never a resolved provider id, which loses the
    ``[1m]`` entitlement) and returns a rebased snapshot, ``None`` when there is
    nothing to rebase. An unknown/absent selection yields a snapshot whose
    ``context_window_tokens`` is ``None`` rather than a fabricated default.
    """

    def rebase_context_usage(
        self, session: SessionRecord, *, model: str | None = None
    ) -> "SessionContextUsage | None":
        """Rebase ``session.context_usage`` to ``model`` (or the durable one)."""
        ...


@dataclass(frozen=True)
class CompactionSummary:
    """What an agent's compaction wrote."""

    text: str
    # Whether it also kept messages word for word.
    keeps_messages: bool = False


@dataclass(frozen=True)
class ForkPlan:
    """What a fork takes from its source when it does not take everything."""

    # Where the fork starts: ``through`` at the beginning, ``message`` at a
    # message, ``compaction`` at the last compaction, ``summary`` from a new one;
    # ``nothing`` keeps none of the conversation.
    kind: Literal["through", "message", "compaction", "summary", "nothing"]
    # The source events the fork's transcript copies, by sequence.
    sequences: frozenset[int] = frozenset()
    # The agent's own cut point, in the form its ``fork_session`` reads;
    # ``None`` forks the whole conversation.
    cut: Any = None
    # The message that opened the turn a fork starts at.
    from_message: str | None = None
    # The message that opened the turn it ends with.
    through_message: str | None = None
    # Whether an end was asked for, which the runtime fills in.
    ends_early: bool = False
    # Whether it ends with the last compaction.
    to_compaction: bool = False
    # The summary of the compaction it starts at.
    summary: str | None = None
    # When that compaction ran.
    compacted_at: datetime | None = None
    # Whether that compaction also kept messages the fork's page does not show.
    keeps_more: bool = False
    # The sequence up to which a fork starting at it cannot be forked again.
    kept_through: int | None = None


@runtime_checkable
class ForkPoints(Protocol):
    """A transport that can fork part of a conversation."""

    async def fork_options(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> ForkOptions:
        """The points this session can be forked at now; ``summary`` is left to
        the runtime. Cheap enough to ask when a menu opens, and starts no agent
        process."""
        ...

    async def plan_fork(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        start: ForkFromCompaction | ForkFromMessage | None,
        end: ForkEnd | None,
    ) -> ForkPlan:
        """Map a start and an end to the agent's conversation, reading only; at
        least one is set. Raises an ``HTTPException`` naming the point when it
        cannot be honoured, before the fork creates anything."""
        ...

    async def compaction_summary(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> "CompactionSummary | None":
        """The summary the session's last compaction wrote, if it can be read."""
        ...


@runtime_checkable
class ContextCompaction(Protocol):
    """An agent that compacts its own context on a command Waypoint sends, for a
    context watch or a fork's new summary. One implementation covers every
    transport the agent runs over."""

    # The message that starts a compaction.
    compact_command: str
    # What the note an ended compaction leaves in the transcript starts with.
    compaction_note: str
    # The rule that lets a session run its own self-compact command without
    # asking, with ``{command}`` for that command; ``None`` when the agent has no
    # permission rules.
    self_compact_allow_rule: str | None
    # Whether text after the command tells the compaction what to keep.
    compact_takes_focus: bool


class SwitchBackOutcome(StrEnum):
    """How an in-place switch back ended."""

    # The session runs its chosen model again.
    SWITCHED = "switched"
    # The session was not in a state to type into; nothing was sent.
    NOT_READY = "not_ready"
    # The keys were sent and the model was not picked.
    FAILED = "failed"


@runtime_checkable
class InPlaceSwitchBack(Protocol):
    """A transport that can put a session back on its chosen model without
    restarting the agent. Its capability flag ``supports_switch_back_in_place``
    is true exactly for the transports that implement it."""

    async def switch_back_in_place(self, session: SessionRecord) -> SwitchBackOutcome:
        """Run ``session.model`` again, keeping the process. On ``SWITCHED`` the
        implementation has recorded it: ``fallback_model`` cleared and the
        transcript noted."""
        ...


class ShellOutputUnavailable(Exception):
    """``run_shell_command`` sent the command, but the agent's stream will not, or
    may not, show it, so no output may follow. The message says why; the command
    may have run."""


@runtime_checkable
class ShellCommands(Protocol):
    """A transport that runs a shell command for the human, as the agent's own
    UI does for ``!``. Its capability flag ``supports_shell_commands`` is true
    exactly for the transports that implement it."""

    async def run_shell_command(self, session: SessionRecord, command: str) -> None:
        """Run ``command`` in the session's folder and return once the agent has
        accepted it, not when it ends. The agent's own stream then carries the
        command and its output as ``UserShell`` events (``user_shell_call`` and
        ``user_shell_result`` in ``backends/events.py``), which the transport
        never records itself. A command sent during a turn is handled as the
        agent does; the transport adds no queue. A refusal is an ``HTTPException``,
        and a command sent whose output cannot be seen raises
        ``ShellOutputUnavailable``."""
        ...


@dataclass(frozen=True)
class StreamMark:
    """What one event says about the streaming of its items."""

    # The event holds a piece of its item's text.
    piece: bool = False
    # Nothing more streams into the event's item.
    finishes_item: bool = False
    # The turn the event names, if any.
    turn: str | None = None
    # ``turn`` is over; an item of it that still streams merges again when it
    # finishes.
    ends_turn: bool = False
    # Every earlier turn is over.
    starts_turn: bool = False


@runtime_checkable
class StreamedItems(Protocol):
    """An agent whose transcript items arrive as several events, which Waypoint
    merges into one once the item has finished (see ``waypoint.item_streams``).
    The agent also tells the runtime when it finishes an item."""

    def stream_mark(self, metadata: Mapping[str, Any]) -> StreamMark:
        """What an event with this metadata says about streaming. Pure; it reads
        stored events as well as live ones."""
        ...


class SlimmedNote(NamedTuple):
    """A turn's note as the agent stores it today."""

    metadata: dict[str, Any]
    # It keeps a copy of content its preview shows only part of.
    holds_more: bool


class TurnNote(Protocol):
    """One stored state of a turn's note."""

    @property
    def turn(self) -> str: ...

    def superseded_by(self, later: Self) -> bool:
        """Whether ``later``, a later state of the turn's note, holds all this
        one does. Pure."""
        ...


@runtime_checkable
class SupersededTurnNotes(StreamedItems, Protocol):
    """An agent that stored a turn's note again at each change to it, where a
    later one can replace an earlier (see ``waypoint.history_cleanup``). Turns
    start and end as ``stream_mark`` says."""

    # What the clean-up calls these notes, in the plural.
    superseded_note_name: str

    def turn_note(self, metadata: Mapping[str, Any]) -> TurnNote | None:
        """The state of a turn's note an event stores, or ``None`` for any other
        event. Pure."""
        ...

    def slim_note(self, metadata: Mapping[str, Any]) -> SlimmedNote | None:
        """A turn's note as it is stored today, or ``None`` where it already is
        so. Pure."""
        ...


@runtime_checkable
class ResultPictures(Protocol):
    """An agent whose tool results can hold pictures in their events (see
    ``waypoint.backends.pictures``).

    The runtime asks about each event whose metadata has a ``payload``, live,
    imported or stored. The split's metadata replaces the event's, and its
    pictures become the event's attachments unless it is a ``tool_call``, which
    only loses them."""

    def split_result_pictures(
        self, text: str, metadata: Mapping[str, Any]
    ) -> PictureSplit | None:
        """Take the pictures out of an event; ``None`` when it holds none. It
        decodes nothing and leaves its input as it is."""
        ...


@runtime_checkable
class RestoreLanes(Protocol):
    """An agent some of whose sessions cannot be started side by side."""

    def restore_lane(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> str | None:
        """Boot restores with the same lane run one after another; on an SSH
        target, only until one runs out of time. ``None`` restores beside every
        other. Applies to restores without a terminal pane."""
        ...


@runtime_checkable
class ShellSessionLookup(Protocol):
    """An agent whose sessions share one process, so their shells name the
    agent's own session id (``shell_session_env_var``) and not Waypoint's."""

    def session_for_shell(self, native_id: str) -> str | None:
        """The session of a shell that names ``native_id``, a subagent's shell
        counting as its session's, or ``None``."""
        ...


@runtime_checkable
class DefaultConfigDirProviding(Protocol):
    """An agent that knows its local config directory when no env override exists."""

    def default_config_dir(self) -> str | None:
        """Return the local default config directory, if the agent has one."""
        ...


@runtime_checkable
class PaneSubmitConfirming(Protocol):
    """A plugin that can read its tmux-wrapped TUI's composer to drive input
    reliably, against two failure modes of a raw ``send-keys`` submit:

    - A freshly relaunched pane (reattach after exit, or a model/permission
      restart) is still booting when the message is sent, so the composer does
      not yet exist and the keystrokes are dropped.
    - The composer exists but absorbs the submit ``Enter`` while ingesting the
      paste — e.g. the Claude TUI loading an image pasted by path — leaving the
      message typed but unsent.

    The tmux transport narrows to this protocol (``isinstance``) and, for a
    plugin that satisfies it, waits for :meth:`pane_ready_for_input` before
    pasting, then sends ``Enter`` and confirms the composer cleared via
    :meth:`confirm_pane_submit`, retrying the keystroke if it was swallowed.
    Agents whose composer submits synchronously simply do not implement it and
    keep the single-``Enter`` path.
    """

    def pane_ready_for_input(self, pane_text: str) -> bool:
        """Return whether the wrapped TUI's composer is rendered and able to
        accept input, given a ``capture-pane`` snapshot. False while the pane is
        still booting (no composer drawn yet), so the transport waits rather than
        pasting into a TUI that will drop the keystrokes."""
        ...

    def pane_shows_blocking_dialog(self, pane_text: str) -> bool:
        """Return whether a modal popup (tool-permission approval, trust prompt,
        AskUserQuestion, model/effort picker) is on screen. Such dialogs capture
        ``Enter`` to select an option, so the transport must not paste a message
        or fire the submit ``Enter`` into one — that would silently approve a
        tool or accept a prompt. Agents that cannot read their dialogs off the
        pane return False (the guard is then a no-op for them)."""
        ...

    def confirm_pane_submit(self, pane_text: str, sent_text: str) -> bool:
        """Return whether the just-sent input has left the composer (submitted),
        given a ``capture-pane`` snapshot of the wrapped TUI and the text that
        was sent. Agents that render input literally check that ``sent_text``
        no longer occupies the composer; ones that transform it (Claude wraps
        typed text and turns image paths into ``[Image]`` chips) check that the
        composer is empty instead."""
        ...


@dataclass(frozen=True)
class PaneView:
    """A pane's visible rows, escape sequences kept, and its terminal cursor."""

    rows: tuple[str, ...]
    cursor_visible: bool
    cursor_x: int
    cursor_y: int


class InputBox(StrEnum):
    """The input box a pane's cursor is in."""

    MESSAGE = "message"
    # Enter runs the box's text as a shell command.
    SHELL = "shell"


@runtime_checkable
class PaneInputBoxReading(Protocol):
    """An agent that can tell whether what is typed into its pane reaches its
    input box.

    The tmux transport types into such an agent's pane, and presses ``Enter``,
    only where :meth:`pane_input_box` finds the box. Everything else counts as a
    dialog, whether or not it is recognised: a dialog answers to keys, some to
    single letters.
    """

    def pane_input_box(self, view: PaneView) -> InputBox | None:
        """Return the box the cursor is in, or None anywhere else."""
        ...

    def confirm_pane_submit(self, pane_text: str, sent_text: str) -> bool:
        """As :meth:`PaneSubmitConfirming.confirm_pane_submit`."""
        ...


@runtime_checkable
class PaneComposerReading(Protocol):
    """A plugin that can tell whether its TUI's composer holds unsent input."""

    def pane_composer_holds_input(self, pane_text: str) -> bool:
        """Return whether the composer holds a typed message that ``Enter``
        submits, given a ``capture-pane`` snapshot. False when a modal dialog
        is open, since ``Enter`` then selects an option instead."""
        ...


@dataclass(frozen=True)
class PaneTypingSpec:
    """How to type a message into an agent's TUI.

    Typed pieces are capped at ``max_event_units`` UTF-16 code units, with
    ``event_separator`` sent between them so the TUI reads each as its own key
    event.
    """

    max_event_units: int
    event_separator: bytes


@runtime_checkable
class PaneTypedInput(Protocol):
    """An agent whose tmux-wrapped TUI treats pasted text differently from typed text.

    The tmux transport and the Terminal compose drawer type this agent's messages
    per :meth:`pane_typing_spec` and paste only image attachment paths.
    """

    def pane_typing_spec(self) -> PaneTypingSpec: ...


class TerminalAppearance(StrEnum):
    """Light/dark surface a terminal pane should adopt for an agent's TUI.

    ``UNKNOWN`` is the safe-degradation value: the plugin could not resolve the
    agent's effective theme (no preference, ``auto``, malformed/unreadable config,
    an unsupported theme form, or a blocked remote probe). Generic terminal code
    maps ``UNKNOWN`` — and any plugin that does not implement
    :class:`TerminalAppearanceResolving` — to the existing dark presentation, so
    the enum never leaks a third value onto the wire.
    """

    LIGHT = "light"
    DARK = "dark"
    UNKNOWN = "unknown"


@runtime_checkable
class TerminalAppearanceResolving(Protocol):
    """An agent that can resolve the light/dark surface its terminal pane wants.

    Per-session and profile-scoped — deliberately *not* a
    :class:`BackendCapabilities` field: the result varies with the session's
    account profile and the user's native agent theme preference, and can change
    after a ``/theme`` swap. The terminal websocket narrows to this protocol
    (``isinstance``) and asks the resolved plugin for the appearance before it
    seeds the pane; a plugin without the protocol keeps the dark default.

    A generic transport that wraps an arbitrary agent (the tmux pane wrapper)
    implements this by delegating to its inner agent plugin through the same
    protocol, so a new agent gains terminal theme sync by implementing
    :meth:`terminal_appearance` alone — no change to the wrapper, the websocket,
    or the frontend.
    """

    async def terminal_appearance(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> TerminalAppearance:
        """Resolve the appearance for ``session``'s terminal pane, reading only
        the session's profile-scoped agent configuration. Must degrade to
        ``UNKNOWN`` (never raise) on any missing/malformed/unreadable input."""
        ...


@runtime_checkable
class BackendPlugin(Protocol):
    """Source of truth for everything backend-specific.

    Steps 3-5 of the refactor migrated each backend's capability
    descriptor, permission catalogue, and control-surface application
    behind this contract. Steps later in the plan extend it with
    lifecycle / thread-discovery / event normalisation methods so the
    runtime can drop the remaining backend literals.
    """

    id: str
    transport_id: str
    label: str
    capabilities: BackendCapabilities
    # Optional agent declaration, read defensively by the registry (a plugin
    # that omits it supports only its own ``transport_id``). ``supported_transports``
    # lists the transport ids the agent can be driven over — its native
    # ``transport_id`` plus any generic pane wrapper it pairs with, e.g.
    # ``("claude_cli", "tmux")`` — and keys the registry's (agent, transport)
    # pair resolution. ``default_transport`` names the one used when a launch
    # request doesn't pin a transport. Generic transport plugins (tmux) leave
    # these at their own transport id. Not Protocol fields: keeping them off the
    # ``runtime_checkable`` surface lets third-party plugins predating them
    # still pass ``isinstance`` and register.
    #
    # ``rate_limit_account(snapshot) -> tuple[str, str] | None`` is another
    # optional method read defensively by the usage dashboard (via
    # ``getattr(plugin, "rate_limit_account", None)``). Agents that scope
    # rate limits to an account (Claude's org/tier, Codex's email/plan)
    # parse their own ``notes`` into ``(account_key, account_label)`` here;
    # plugins that omit it fall back to a session-scoped dashboard bucket.
    # It can be called from any thread, so it must only read the snapshot.
    # Kept off the Protocol surface for the same predating-plugin reason.
    #
    # ``default_env: dict[str, str]`` is env the agent runs better with, layered
    # under the others by ``runtime._plugin_env``; plugins that omit it add none.
    # Kept off the Protocol surface for the same predating-plugin reason.
    #
    # ``validate_new_session_selection(runtime, model, effort, launch_target_id)
    # -> None`` is another optional method, mixed in via
    # :class:`DefaultLaunchContract` and read defensively by
    # ``SessionRuntime.create_session`` (via
    # ``getattr(plugin, "validate_new_session_selection", None)``). It is a
    # new-session preflight: agents that can prove a model/effort combination
    # the installed CLI won't honor raise ``ValueError`` to reject the
    # launch; anything they can't judge (an unrecognized or free-text model)
    # must return ``None`` and let the launch proceed. The default is a
    # no-op. Never consulted for resume / set-model / set-effort — only for
    # brand-new sessions.
    # Pydantic model used by the dispatcher in api.py to validate the
    # JSON body of POST /api/backends/{id}/sessions/import. ``None`` for
    # plugins that don't accept thread imports — the dispatcher gates on
    # ``capabilities.supports_thread_import`` first, so this only needs
    # to be set when that capability is True.
    import_request_schema: type[BaseModel] | None
    # Subclass of ``PluginConfig`` that the YAML validator parses
    # ``plugin_configs.<plugin_id>`` into. Plugins without bespoke
    # configuration can point at ``PluginConfig`` itself.
    config_schema: type[PluginConfig]
    # Subclass of ``PluginLaunchTargetConfig`` parsed out of
    # ``ssh_targets[*].plugin_configs.<plugin_id>``. Plugins without
    # per-target knobs beyond ``remote_bin`` point at the base class.
    launch_target_schema: type[PluginLaunchTargetConfig]
    # Env vars the plugin requires on every tmux-wrapped CLI invocation
    # (local and SSH-remote). Merged into the launch command in
    # ``_command_for_backend`` over the target's ``remote_env`` and a session's
    # launch env, as ``runtime._plugin_env`` layers them.
    extra_env: dict[str, str]

    def transport_view(self, runtime: "SessionRuntime") -> TransportAdapter:
        """Return a TransportAdapter routing send/interrupt/etc. for this plugin."""
        ...

    def validate_permission_mode(self, mode: str | None) -> str | None:
        """Validate a user-supplied permission mode for this backend.

        Returns the canonical mode string when accepted, ``None`` when
        the caller didn't pick one (so the runtime falls back to its
        defaults), and raises ``HTTPException`` for unknown modes.
        """
        ...

    async def apply_permission_mode(
        self, runtime: "SessionRuntime", session: SessionRecord, mode: str
    ) -> None:
        """Apply a validated permission mode mid-session.

        Only invoked when the plugin advertises
        ``supports_set_permission_mode_inline`` or
        ``supports_set_permission_mode_with_restart``.
        """
        ...

    async def apply_model(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        model: str | None,
    ) -> None:
        """Apply a model swap mid-session.

        Only invoked when the plugin advertises
        ``supports_set_model_inline=True``.
        """
        ...

    async def apply_effort(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        effort: str | None,
    ) -> bool:
        """Apply an effort swap mid-session.

        Returns ``True`` when the runtime should publish a system note
        announcing the swap (e.g. Claude restarts the CLI to pick up a
        new ``--effort``). Codex applies effort silently per turn so
        returns ``False``.
        """
        ...

    def effort_swap_message(self, effort: str | None) -> str:
        """User-visible system note text for an effort swap announcement."""
        ...

    async def list_models(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None = None,
        include_hidden: bool = False,
        account_profile_id: str | None = None,
    ) -> dict[str, Any]:
        """Return the model catalogue payload served by ``/api/backends/{id}/models``.

        ``account_profile_id`` scopes the discovery to a named account profile's
        config dir (via ``runtime.discovery_env``) so a live catalogue reflects
        the account the session will launch under; ``None`` uses the process
        default. Backends with a static catalogue may ignore it.
        """
        ...

    async def list_command_completions(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        *,
        trigger: str = "/",
        force_refresh: bool = False,
    ) -> list[CommandCompletion]:
        """Return command or skill completions available in a session."""
        ...

    async def restore_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Restore a previously-running session after a runtime restart."""
        ...

    async def list_threads(
        self,
        runtime: "SessionRuntime",
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> list[Any]:
        """Return importable thread summaries for this backend.

        Each plugin returns its own summary type (CodexThreadSummary,
        ClaudeThreadSummary). The API serialises via ``model_dump`` so
        the wire shape is plugin-controlled. ``account_profile_id`` scopes the
        enumeration to a named account profile's config dir (via
        ``runtime.discovery_env``); ``None`` uses the process default.
        """
        ...

    async def import_thread(
        self, runtime: "SessionRuntime", request: Any, *, agent: str | None = None
    ) -> SessionRecord:
        """Import an existing backend-side thread as a Waypoint session.

        ``agent`` is the agent id the imported session is persisted under. It
        differs from ``self.id`` when a sibling plugin drives a pinned
        transport (e.g. the tty-tail driver imports a Claude thread, persisting
        ``backend=claude_code``). ``None`` defaults to ``self.id`` — the
        behavior when no transport is pinned.
        """
        ...

    async def delete_thread(
        self,
        runtime: "SessionRuntime",
        thread_id: str,
        launch_target_id: str | None = None,
        account_profile_id: str | None = None,
    ) -> bool:
        """Delete a resumable backend-side thread's on-disk transcript.

        Returns ``True`` when a transcript matching ``thread_id`` was found
        and removed, ``False`` when none matched. ``launch_target_id`` selects
        the SSH target whose store to delete from (``None`` = local);
        ``account_profile_id`` scopes to a named account profile's config dir
        (via ``runtime.discovery_env``), ``None`` = process default. Only
        invoked for plugins that advertise
        ``capabilities.supports_thread_delete``; the API gates on it first.
        """
        ...

    async def create_session(
        self,
        runtime: "SessionRuntime",
        request: Any,
        *,
        session_id: str,
        launch_target: Any,
        title: str,
        raw_log: Any,
        structured_log: Any,
        git_meta: Any,
        permission_mode: str | None,
        resolved_model: str | None,
        resolved_effort: str | None,
    ) -> SessionRecord:
        """Spawn a new session for this backend."""
        ...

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
        """Fork an existing session into a new branch. Copy its transcript with
        ``runtime.clone_transcript``, which also copies its attachments, and
        note the fork with ``runtime.record_fork_note``. With a ``plan`` the
        agent keeps only what ``plan.cut`` says, or the call fails. A failed
        call leaves no thread, transcript copy or pane behind."""
        ...

    async def maybe_handle_input(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        request: Any,
    ) -> SessionRecord | None:
        """Optional pre-send hook for slash routing.

        Return ``None`` to let the runtime forward the user input to
        ``transport.send_input``. Return a populated ``SessionRecord``
        to short-circuit (e.g. Codex's ``/compact`` slash routes
        through ``thread/compact/start`` instead of stdin).
        """
        ...

    async def answer_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        answer: str,
        tool_use_id: str | None,
        answers: list[dict[str, Any]] | None,
    ) -> SessionRecord:
        """Respond to a Claude AskUserQuestion tool call."""
        ...

    async def approve_plan(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        plan_item_id: str,
        decision: str,
        text: str | None,
    ) -> SessionRecord:
        """Apply a plan-approval decision (accept / decline / cancel)."""
        ...

    async def post_approval(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Run any side effects triggered by an approval response.

        Claude flips the CLI's permission mode after an ExitPlanMode
        approval; the plugin syncs the runtime + broadcast here so the
        UI pill reflects the new mode.
        """
        ...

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
        """Promote an open ``/btw`` side-question into a real session.

        Adopts the aside's forked thread as a new managed session (handing off
        the thread, not deleting it) and drops the side-question record.
        Backends without side-question support raise ``HTTPException(400)``.
        """
        ...

    async def dismiss_side_question(
        self,
        runtime: "SessionRuntime",
        session: SessionRecord,
        side_question_id: str,
    ) -> None:
        """Resolve a ``/btw`` side-question: drop its record, delete its forked
        thread, and broadcast the removal. Backends without side-question
        support raise ``HTTPException(400)``.
        """
        ...

    def setup(self, runtime: "SessionRuntime") -> None:
        """One-shot initialisation hook called from ``SessionRuntime.__init__``.

        Plugins use this to build their adapter, hook bundles, and any
        per-process resources. Default is a no-op so plugins that
        don't need bootstrapping (Tmux fallback) opt out.
        """
        ...

    async def shutdown(self, runtime: "SessionRuntime") -> None:
        """Tear down per-process resources owned by this plugin.

        Called from ``SessionRuntime.stop`` so plugins can close their
        adapter (kill subprocesses, drain queues, close SDK clients) in
        the same order they were brought up. Default is a no-op for
        plugins that don't own any background state.
        """
        ...

    def is_available_for_managed_launch(self, runtime: "SessionRuntime") -> bool:
        """Whether the plugin is ready to spawn a fresh managed session.

        Structured backends use this to signal that their adapter
        bootstrap (Claude's hook bundle, a future OAuth handshake, …)
        succeeded. The runtime falls back to the tmux plugin when the
        answer is False, preserving the ``backend == "claude_code"``
        fallback path without naming a specific backend.
        """
        ...

    def remote_executable(self, launch_target: "SshLaunchTargetConfig") -> str:
        """Return the absolute or PATH-resolvable binary name for this
        backend on a given SSH launch target.

        Used by the tmux fallback when wrapping a remote ``claude`` /
        ``codex`` invocation. Plugins typically read
        ``launch_target.remote_bin_for(self.id, self.capabilities.cli_binary)``
        so users can pin a remote install path via the per-target
        ``remote_bins`` mapping. Wrapper plugins that never get
        launched themselves (tmux) can return an empty string — the
        runtime only calls this on the inner backend.
        """
        ...

    async def terminate_session(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Tear down any in-process state for ``session``.

        Called before re-restoring an EXITED/ERROR session so the prior
        adapter slot (Claude/Codex stream watchers, subprocess handles)
        is dropped instead of left dangling. Default is a no-op.
        """
        ...

    def native_thread_id(self, session: SessionRecord) -> str | None:
        """Return the backend-native thread/conversation id, if any.

        Generic code never reads ``transport_state`` keys directly; this
        exposes the id a user would pass to the raw CLI (e.g. ``claude
        --resume <id>``) so it can be surfaced for recovery. Plugins
        without a resumable native id return ``None``.
        """
        ...

    def native_thread_artifacts(
        self, session: SessionRecord, config_dir: str | None = None
    ) -> list[Path]:
        """On-disk artifact file(s) needed to resume this session's native
        thread, resolved under ``config_dir`` (the backend's config/state root,
        e.g. a target account profile's ``CLAUDE_CONFIG_DIR``/``CODEX_HOME``).

        ``config_dir=None`` resolves under the process default. Returns ``[]``
        when the thread isn't present under that root — the signal that a
        target profile can't yet see it — or when the backend has no resumable
        native store. Used by account-profile switching to verify/copy the
        transcript before restore.
        """
        ...

    def native_thread_artifact_glob(self, session: SessionRecord) -> str | None:
        """Glob pattern, relative to a config dir, matching this session's
        native thread artifact file(s) on disk (e.g.
        ``projects/*/<uuid>.jsonl``).

        Reuses the same needle :meth:`AgentLaunchContract.conversation_exists`
        checks, so local and remote transcript-availability discovery
        (:mod:`waypoint.backends.transcript_fs`) share one declared pattern
        instead of re-deriving backend-specific path knowledge per IO backend.
        ``None`` when the backend has no resumable native store, or the
        session has no native thread id yet to search for.
        """
        ...

    def on_session_deleted(
        self, runtime: "SessionRuntime", session: SessionRecord
    ) -> None:
        """Hook fired after a session row is deleted from storage.

        Plugins that cache cross-session metadata (e.g. Claude's remote
        thread enumerator) invalidate here so the next listing reflects
        the deletion.
        """
        ...

    def create_context_usage_source(
        self, session: SessionRecord, runtime: "SessionRuntime"
    ) -> "ContextUsageSource | None":
        """Return a background source that publishes context usage, or ``None``.

        Only called for sessions whose active transport has
        ``is_structured == False``.  The runtime starts the returned source as a
        tracked asyncio task and cancels it when the session exits.
        Default returns ``None`` (no-op).
        """
        ...

    def register_routes(self, app: "FastAPI", context: Any) -> None:
        """Optional FastAPI route-registration hook.

        Called once during ``create_app`` after the runtime is built.
        The Claude plugin uses this to mount its PreToolUse approval
        webhook; other plugins can mount internal routes (OpenCode
        webhook receiver, Codex stream proxies) without touching
        ``api.py``.
        """
        ...


@runtime_checkable
class AgentLaunchContract(Protocol):
    """Transport-agnostic launch knowledge an agent exposes.

    A *generic* transport — the tmux pane wrapper and the tty-tail driver —
    drives any agent without knowing which one it is. The agent-specific
    bits of that flow (how to pin model/effort/permission at startup, how to
    resume a thread, how the agent's native conversation id is discovered)
    are the agent's knowledge, not the transport's.

    Historically these lived as ``if backend == "claude_code"`` /
    ``if backend == "codex"`` branches inside ``backends/tmux/plugin.py`` —
    the exact per-backend branching the plugin architecture forbids
    everywhere else. This contract relocates them onto the agent: a generic
    transport calls ``registry.get(session.backend)`` and dispatches through
    these methods, so a new agent gets pane-wrapping for free and tmux holds
    no backend literals.

    Agent plugins satisfy this by mixing in :class:`DefaultLaunchContract`
    and overriding the methods their CLI actually supports.
    """

    def launch_flags(
        self,
        *,
        model: str | None,
        effort: str | None,
        permission_mode: str | None,
    ) -> list[str]:
        """CLI flags that pin model / effort / permission at process start.

        Mirrors the structured-launch flag set the user picks in the launch
        panel, for the interactive CLI a pane wrapper spawns. Omit flags the
        CLI does not accept (e.g. codex has no ``--effort``). Includes
        :meth:`required_launch_flags`.
        """
        ...

    def required_launch_flags(self) -> list[str]:
        """Single-token flags every launch needs, whatever it pins. A
        reconnect adds the ones stored launch args lack."""
        ...

    def pregenerate_thread_id(self) -> str | None:
        """A thread/conversation id to pass at launch, or ``None``.

        Claude accepts ``--session-id <uuid>`` so the id is known before the
        first turn; codex only reveals its id after the first persist, so it
        returns ``None`` and relies on :meth:`capture_thread_id`.
        """
        ...

    def resume_args(self, thread_id: str, prior_args: list[str]) -> list[str]:
        """Translate launch args into the CLI's resume form.

        Claude prepends ``--resume <id>`` (scrubbing any prior
        ``--session-id`` / ``--resume``); codex prepends the ``resume <id>``
        subcommand. Agents with no resume contract return ``prior_args``
        unchanged.
        """
        ...

    async def conversation_exists(
        self,
        thread_id: str,
        cwd: str,
        launch_target: "SshLaunchTargetConfig | None",
        config_dir: str | None = None,
    ) -> bool:
        """Whether the agent has persisted ``thread_id`` to disk yet.

        Both Claude and Codex defer conversation-file creation until first
        input; resuming a never-written thread makes the CLI exit with "no
        conversation found", so callers gate resume on this. Checks the
        local filesystem, or the remote one over SSH when ``launch_target``
        is set. ``config_dir`` overrides the agent's state root (the value of
        its ``config_dir_env_var`` in the session's launch env, e.g.
        ``CLAUDE_CONFIG_DIR``/``CODEX_HOME``); ``None`` uses the default. A
        pane-wrapping transport that resumes under a switched account profile
        must pass it, or the check reads the default root and the thread is
        never found — forking a new conversation instead of resuming.
        """
        ...

    async def capture_thread_id(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        cwd: str,
        since: datetime,
        launch_target: "SshLaunchTargetConfig | None",
    ) -> None:
        """Best-effort discovery of the native thread id after launch.

        For agents whose id only appears post-launch (codex writes a
        ``rollout-<ts>-<uuid>.jsonl`` on first persist), this polls for it
        and stores ``transport_state.thread_id`` so a later reconnect can
        resume. A no-op for agents that pregenerate the id.
        """
        ...


class DefaultLaunchContract:
    """Inert defaults for :class:`AgentLaunchContract`.

    Agent plugins mix this in and override the methods their CLI supports.
    The defaults are the correct behaviour for an agent with no pane-wrapper
    launch knobs and no resumable thread: no extra flags, no pregenerated id,
    verbatim resume args, no on-disk thread to find.
    """

    def launch_flags(
        self,
        *,
        model: str | None = None,
        effort: str | None = None,
        permission_mode: str | None = None,
    ) -> list[str]:
        return []

    def required_launch_flags(self) -> list[str]:
        return []

    def pregenerate_thread_id(self) -> str | None:
        return None

    def resume_args(self, thread_id: str, prior_args: list[str]) -> list[str]:
        return list(prior_args)

    async def conversation_exists(
        self,
        thread_id: str,
        cwd: str,
        launch_target: "SshLaunchTargetConfig | None",
        config_dir: str | None = None,
    ) -> bool:
        return False

    async def capture_thread_id(
        self,
        runtime: "SessionRuntime",
        session_id: str,
        cwd: str,
        since: datetime,
        launch_target: "SshLaunchTargetConfig | None",
    ) -> None:
        return None

    def validate_new_session_selection(
        self,
        runtime: "SessionRuntime",
        model: str | None,
        effort: str | None,
        launch_target_id: str | None,
    ) -> None:
        """New-session preflight: raise to reject a model/effort combo.

        Called once by ``SessionRuntime.create_session``, before the process
        is spawned, so a combination the installed CLI is known not to
        support (e.g. an effort level too new for the detected binary)
        fails fast with a clear message instead of the CLI silently
        rejecting or downgrading the flag. Must raise ``ValueError`` to
        reject; anything else -- including a model this agent doesn't
        recognize (free text is allowed) -- returns ``None`` and lets the
        launch proceed. The default is a no-op: agents override this only
        when they can prove a combination is unsupported.
        """
        return None
