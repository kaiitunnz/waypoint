from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ModelSource(StrEnum):
    STATIC = "static"
    LIVE_RPC = "live_rpc"
    NONE = "none"


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class PermissionModeSpec(_FrozenModel):
    id: str
    label: str
    description: str | None = None
    requires_session_restart: bool = False


class SlashCommandSpec(_FrozenModel):
    name: str
    description: str | None = None
    argument_hint: str | None = None


class AgentCapabilities(_FrozenModel):
    """What the agent (the CLI / protocol) can do, independent of how a
    session drives it.

    These are properties of the coding agent itself — its model catalogue,
    permission-mode vocabulary, thread/fork story, slash commands — and stay
    the same whether the agent is driven through a structured adapter or a
    tmux pane. ``supports_plan_approval`` and ``supports_config_overrides``
    are not in the original split brief but are agent traits (claude's plan
    gate, codex's ``--config`` wrapping), so they live here.
    """

    model_source: ModelSource = ModelSource.NONE
    permission_modes: tuple[PermissionModeSpec, ...] = ()
    effort_levels: tuple[str, ...] = ()
    slash_commands: tuple[SlashCommandSpec, ...] = ()
    approval_decisions: tuple[str, ...] = ("approve", "decline")
    supports_thread_discovery: bool = False
    supports_thread_import: bool = False
    # The agent consumes a durable model selection at thread import (persisted on
    # the session and used as the context-window denominator). Drives whether the
    # Resume panel offers a model picker; agents without it (Codex today) would
    # silently drop the field, so the picker must stay hidden for them.
    supports_thread_import_model: bool = False
    supports_thread_delete: bool = False
    supports_fork: bool = False
    supports_plan_approval: bool = False
    supports_approval_note: bool = False
    supports_attachments: bool = False
    supports_custom_cli_args: bool = False
    supports_config_overrides: bool = False
    supports_slash_compact: bool = False
    # Whether ``launch_flags`` carry the model / the effort. A terminal (tmux)
    # launch passes only those flags; structured transports set both per session.
    supports_terminal_launch_model: bool = True
    supports_terminal_launch_effort: bool = True
    cli_binary: str | None = None
    target_aliases: tuple[str, ...] = ()
    badges: dict[str, str] = Field(default_factory=dict)
    # The env var this agent's CLI reads for its config/state root
    # (``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME``). ``None`` means the agent has no
    # config-dir concept and cannot participate in account-profile switching.
    config_dir_env_var: str | None = None
    # Human label for where this agent keeps its resumable native thread under
    # the config-dir root (e.g. ``projects`` for Claude, ``sessions`` for
    # Codex). ``None`` when the agent exposes no resumable native store.
    native_thread_store: str | None = None
    # The env var this agent's shell tool sets to the agent's own session id,
    # for an agent whose sessions share one process.
    shell_session_env_var: str | None = None


class TransportCapabilities(_FrozenModel):
    """What the transport (how the agent is driven) can do.

    These are properties of the channel — structured stream vs scraped pane,
    whether a detached session can be resumed/re-attached, which control
    knobs can be set inline vs require a restart, and whether this transport
    is the managed-launch fallback. ``supports_terminate`` is a transport
    trait (can the channel tear a session down) not in the original brief but
    placed here for that reason.
    """

    is_structured: bool
    supports_resume: bool
    supports_reattach_after_exit: bool = False
    supports_terminate: bool = True
    supports_set_model_inline: bool = False
    # The transport can change the model by restarting the protocol process
    # (claude_tty respawns the pane with a new ``--model``) rather than applying
    # it mid-stream. Mirrors ``supports_set_effort_with_restart``; widens the
    # gate around ``apply_model`` so a restart-only transport need not also
    # claim ``supports_set_model_inline`` (which would misreport the swap as
    # free). The frontend reads it to confirm before the restart.
    supports_set_model_with_restart: bool = False
    supports_set_effort_inline: bool = False
    supports_set_effort_with_restart: bool = False
    supports_set_permission_mode_inline: bool = False
    # The transport applies a permission-mode change by restarting the session
    # (claude_tty); the frontend confirms first.
    supports_set_permission_mode_with_restart: bool = False
    settings_change_interrupts_turn: bool = False
    # The transport can apply restart-scoped launch-settings edits (env, args,
    # config overrides, account profile) by terminating and restoring the
    # session, not just the inline model/effort/permission knobs. Requires
    # ``supports_reattach_after_exit``.
    supports_launch_settings_with_restart: bool = False
    # The transport drives the agent in a live terminal pane (a pty). The
    # runtime tails its raw log to scrape session state, and the frontend can
    # mirror the pane over the terminal websocket. True for the generic tmux
    # wrapper only; structured transports (including claude_tty, which runs in
    # a pane but is tailed from its transcript) publish to the event stream.
    live_terminal: bool = False
    # The transport exposes a tmux pane that the terminal websocket can mirror.
    # Unlike live_terminal (raw-scrape-only), a terminal pane may be read-only
    # (terminal_interactive=False) or fixed-size (terminal_resizable=False).
    has_terminal_pane: bool = False
    # The terminal pane accepts free-form keyboard input forwarded from the
    # frontend (xterm ``onData``, the compose drawer, mouse). False for
    # claude_tty, whose primary input surface is the structured chat.
    terminal_interactive: bool = False
    # The terminal pane accepts discrete injected input — the key-bar chips
    # (Esc/Enter/arrows/^C) and scroll-wheel events — without opening the pane
    # to free-form typing. An escape hatch for driving the TUI when the
    # structured surface can't (unexpected dialogs, scrolling history). Implied
    # by terminal_interactive; also True for claude_tty.
    terminal_key_injection: bool = False
    # The terminal pane's dimensions can be driven by the client viewport.
    # False for claude_tty (pane is managed by the structured relaunch cycle).
    terminal_resizable: bool = False
    # The transport runs a shell command for the human (``ShellCommands`` in
    # ``backends/base.py``): the ``!`` of the agent's own UI. The frontend offers
    # shell mode in the composer only where it is set.
    supports_shell_commands: bool = False
    # The transport implements ``InPlaceSwitchBack`` (``backends/base.py``).
    supports_switch_back_in_place: bool = False
    # What of a conversation a fork can keep besides all of it: ``through`` a
    # turn, ``from`` one, and what its last ``compaction`` left. A transport
    # naming any implements ``ForkPoints`` (``backends/base.py``).
    fork_keeps: tuple[str, ...] = ()
    is_fallback_for_managed_launch: bool = False


class BackendCapabilities(_FrozenModel):
    """Flat compatibility aggregate over the agent / transport split.

    A session is an (agent, transport) pair, and capabilities partition along
    that axis — see :class:`AgentCapabilities` and :class:`TransportCapabilities`.
    This flat model is retained as the single descriptor a plugin declares and
    the runtime/API read: its field set and order are frozen so the
    ``GET /api/backends`` payload stays byte-identical, and :meth:`split`,
    :meth:`agent_capabilities`, :meth:`transport_capabilities`, and
    :meth:`from_split` bridge to the two axis models. Migrating plugins to
    declare the two halves directly (and a per-axis registry) is left to a
    later phase; this is the thin compat layer.
    """

    is_structured: bool
    supports_resume: bool
    # The plugin's ``restore_session`` knows how to bring an EXITED or
    # ERROR record back to ``STARTING`` — by re-spawning the subprocess
    # (structured plugins) or by relaunching a fresh tmux session with
    # stored args (tmux fallback). Plugins without this capability are
    # rejected from the reattach endpoint with a 400.
    supports_reattach_after_exit: bool = False
    supports_terminate: bool = True
    supports_set_model_inline: bool = False
    # The plugin can change the model by restarting the protocol process
    # (claude_tty: stop the pane + respawn with a new --model) rather than
    # applying it mid-stream. Mirrors ``supports_set_effort_with_restart`` and
    # widens the gate around ``apply_model`` so a restart-only transport need
    # not also claim ``supports_set_model_inline`` (which would misreport the
    # swap as free). The frontend reads it to confirm before the restart.
    supports_set_model_with_restart: bool = False
    supports_set_effort_inline: bool = False
    # The plugin can change effort by restarting the protocol process
    # (Claude: stop CLI + respawn with a new --effort) rather than
    # applying it mid-stream. Effectively widens the gate around
    # ``apply_effort`` so plugins that surface a "swap with restart"
    # path don't have to also claim ``supports_set_effort_inline``.
    supports_set_effort_with_restart: bool = False
    supports_set_permission_mode_inline: bool = False
    # The plugin applies a permission-mode change by restarting the session
    # (claude_tty); the frontend confirms first.
    supports_set_permission_mode_with_restart: bool = False
    # Applying a model/permission-mode/effort change relaunches the session
    # process, so doing it mid-turn interrupts the running turn. claude_tty
    # is the only backend like this today: every swap, except a switch back it
    # picks in place, kills the pane and respawns ``--resume``. The frontend
    # reads this to warn before changing settings on a running session.
    settings_change_interrupts_turn: bool = False
    # The transport can apply restart-scoped launch-settings edits (env, args,
    # config overrides, account profile) via terminate+restore. Requires
    # supports_reattach_after_exit. Drives the live launch-settings API.
    supports_launch_settings_with_restart: bool = False
    # The transport drives the agent in a live terminal pane (a pty): the
    # runtime tails its raw log to scrape state and the frontend can mirror the
    # pane over the terminal websocket. True for the generic tmux wrapper only.
    live_terminal: bool = False
    # The transport exposes a tmux pane the terminal websocket can mirror.
    has_terminal_pane: bool = False
    # The terminal pane accepts free-form keyboard input forwarded from the
    # frontend (xterm onData, compose drawer, mouse).
    terminal_interactive: bool = False
    # The terminal pane accepts discrete injected input (key-bar chips, scroll
    # wheel) without opening it to free-form typing. Implied by
    # terminal_interactive; also True for claude_tty as an escape hatch.
    terminal_key_injection: bool = False
    # The terminal pane's dimensions can be driven by the client viewport.
    terminal_resizable: bool = False
    # Mirrors TransportCapabilities.
    supports_shell_commands: bool = False
    # Mirrors TransportCapabilities.
    supports_switch_back_in_place: bool = False
    # Mirrors TransportCapabilities.
    fork_keeps: tuple[str, ...] = ()
    supports_thread_discovery: bool = False
    supports_thread_import: bool = False
    # The agent consumes a durable model selection at thread import; drives the
    # Resume panel's model picker (see AgentCapabilities for the full note).
    supports_thread_import_model: bool = False
    # The plugin can delete a resumable thread's on-disk transcript via
    # ``delete_thread``. Drives the delete affordance in the frontend's
    # resume list.
    supports_thread_delete: bool = False
    supports_fork: bool = False
    supports_plan_approval: bool = False
    supports_slash_compact: bool = False
    supports_approval_note: bool = False
    # The plugin's transport accepts uploaded attachments alongside text
    # input. Every backend that sets this delivers images natively where it
    # can (inline content blocks / local image items / file parts) and falls
    # back to appending the host file path for other files; the universal
    # fallback is plain path-insertion (tmux). Drives whether the frontend
    # composer shows the upload affordance.
    supports_attachments: bool = False
    permission_modes: tuple[PermissionModeSpec, ...] = ()
    effort_levels: tuple[str, ...] = ()
    model_source: ModelSource = ModelSource.NONE
    slash_commands: tuple[SlashCommandSpec, ...] = ()
    approval_decisions: tuple[str, ...] = ("approve", "decline")
    badges: dict[str, str] = Field(default_factory=dict, exclude=True)
    # CLI binary used when this backend is launched in attached-tmux
    # fallback mode. ``None`` means the plugin doesn't ship a CLI
    # entry-point and can't be paired with the tmux transport.
    supports_custom_cli_args: bool = False
    # Plugin exposes a separate ``config_overrides`` input alongside ``cli_args``
    # whose entries are wrapped (e.g. as ``--config K=V`` for codex) rather than
    # passed through as raw flags. Only codex sets this today.
    supports_config_overrides: bool = False
    # Mirrors AgentCapabilities.
    supports_terminal_launch_model: bool = True
    supports_terminal_launch_effort: bool = True
    cli_binary: str | None = None
    # The env var this agent's CLI reads for its config/state root
    # (CLAUDE_CONFIG_DIR / CODEX_HOME); None when it has no config-dir concept.
    config_dir_env_var: str | None = None
    # Label for where this agent keeps its resumable native thread under the
    # config-dir root (projects for Claude, sessions for Codex); None if absent.
    native_thread_store: str | None = None
    # Mirrors AgentCapabilities.
    shell_session_env_var: str | None = None
    # Substrings (case-insensitive) used to infer a backend from a tmux
    # target name when the user attaches to an existing pane without
    # specifying which CLI is running there.
    target_aliases: tuple[str, ...] = ()
    # Marks this plugin as the wrapper used when a structured plugin's
    # adapter isn't ready (or it isn't structured at all). The runtime
    # routes managed-session creation here when the requested plugin
    # opts out via ``is_available_for_managed_launch=False``. Exactly
    # one registered plugin should set this to ``True``; today only
    # the tmux fallback does.
    is_fallback_for_managed_launch: bool = False

    @property
    def supports_account_profile_with_restart(self) -> bool:
        """Account-profile switching is the product of the two axes.

        Derived, not declared: the composed ``(agent, transport)`` session
        supports it iff the agent owns a config-dir env var and the transport
        can apply restart-scoped launch-settings edits. Kept a property (not a
        field) so it stays off the flat/axis partition.
        """
        return (
            bool(self.config_dir_env_var) and self.supports_launch_settings_with_restart
        )

    def agent_capabilities(self) -> AgentCapabilities:
        """Project the agent-axis subset (CLI/protocol traits)."""
        return AgentCapabilities(
            model_source=self.model_source,
            permission_modes=self.permission_modes,
            effort_levels=self.effort_levels,
            slash_commands=self.slash_commands,
            approval_decisions=self.approval_decisions,
            supports_thread_discovery=self.supports_thread_discovery,
            supports_thread_import=self.supports_thread_import,
            supports_thread_import_model=self.supports_thread_import_model,
            supports_thread_delete=self.supports_thread_delete,
            supports_fork=self.supports_fork,
            supports_plan_approval=self.supports_plan_approval,
            supports_approval_note=self.supports_approval_note,
            supports_attachments=self.supports_attachments,
            supports_custom_cli_args=self.supports_custom_cli_args,
            supports_config_overrides=self.supports_config_overrides,
            supports_slash_compact=self.supports_slash_compact,
            supports_terminal_launch_model=self.supports_terminal_launch_model,
            supports_terminal_launch_effort=self.supports_terminal_launch_effort,
            cli_binary=self.cli_binary,
            target_aliases=self.target_aliases,
            badges=self.badges,
            config_dir_env_var=self.config_dir_env_var,
            native_thread_store=self.native_thread_store,
            shell_session_env_var=self.shell_session_env_var,
        )

    def transport_capabilities(self) -> TransportCapabilities:
        """Project the transport-axis subset (how the agent is driven)."""
        return TransportCapabilities(
            is_structured=self.is_structured,
            supports_resume=self.supports_resume,
            supports_reattach_after_exit=self.supports_reattach_after_exit,
            supports_terminate=self.supports_terminate,
            supports_set_model_inline=self.supports_set_model_inline,
            supports_set_model_with_restart=self.supports_set_model_with_restart,
            supports_set_effort_inline=self.supports_set_effort_inline,
            supports_set_effort_with_restart=self.supports_set_effort_with_restart,
            supports_set_permission_mode_inline=self.supports_set_permission_mode_inline,
            supports_set_permission_mode_with_restart=(
                self.supports_set_permission_mode_with_restart
            ),
            settings_change_interrupts_turn=self.settings_change_interrupts_turn,
            supports_launch_settings_with_restart=self.supports_launch_settings_with_restart,
            live_terminal=self.live_terminal,
            has_terminal_pane=self.has_terminal_pane,
            terminal_interactive=self.terminal_interactive,
            terminal_key_injection=self.terminal_key_injection,
            terminal_resizable=self.terminal_resizable,
            supports_shell_commands=self.supports_shell_commands,
            supports_switch_back_in_place=self.supports_switch_back_in_place,
            fork_keeps=self.fork_keeps,
            is_fallback_for_managed_launch=self.is_fallback_for_managed_launch,
        )

    def split(self) -> tuple[AgentCapabilities, TransportCapabilities]:
        """The (agent, transport) pair this descriptor flattens."""
        return self.agent_capabilities(), self.transport_capabilities()

    @classmethod
    def from_split(
        cls, agent: AgentCapabilities, transport: TransportCapabilities
    ) -> "BackendCapabilities":
        """Recompose a flat descriptor from the two axis models.

        The path a future phase uses once plugins declare the halves
        directly; round-trips with :meth:`split`.
        """
        return cls(**transport.model_dump(), **agent.model_dump())
