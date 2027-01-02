# Coding-agent backend plugins

Waypoint orchestrates each coding session as an **(agent, transport) pair** through a plugin registry. The *agent* (`claude_code`, `codex`, `opencode`) owns the protocol, model/thread discovery, the event normalizer, and the `AgentLaunchContract` — the transport-agnostic launch knowledge (`launch_flags`, `required_launch_flags`, `pregenerate_thread_id`, `resume_args`, `conversation_exists`, `capture_thread_id`). The *transport* (a native structured adapter per agent, the generic `tmux` pane wrapper, or the `claude_tty` tty-tail) owns `send`, `interrupt`, `approval`, and lifecycle, and declares the channel flags `is_structured` / `supports_resume` / the inline-set knobs.

The split matters because the generic transports drive *any* agent without knowing which one it is: the launch knowledge lives on the agent, so the `tmux` pane wrapper holds **no** `if backend == "codex"` branches — it calls `registry.get(session.backend)` and dispatches through the `AgentLaunchContract`. A new agent gets pane-wrapping for free.

The runtime, API, scheduler, storage, and frontend catalog all dispatch by plugin id; adding a new agent or transport means writing a plugin module, not editing the core. This doc covers the design, the two contracts a plugin satisfies, the capability split, and recipes for shipping a new agent or transport.

## Goals

- One place per plugin for everything it owns, with no concern
  implemented twice: an agent owns protocol, model/thread discovery,
  event normalization, route registration, and the launch contract; a
  transport owns the control surface and lifecycle (send, interrupt,
  approval, teardown).
- The runtime — and the generic transports — stay agent-agnostic. No
  `if backend == "codex"` branches anywhere in `runtime.py`, `api.py`,
  `scheduler.py`, or `backends/tmux/`.
- The frontend reads a live catalog (`/api/backends`) so picker
  dropdowns, badge palettes, permission-mode lists, and slash-command
  hints update without TypeScript edits.
- New protocol-version bumps for an existing agent stay inside that
  agent's module.

## Architecture at a glance

```
backend/src/waypoint/
├── runtime.py           ← generic dispatcher (no backend literals)
├── api.py               ← generic REST (/api/backends/{id}/...)
├── scheduler.py         ← generic; consults plugin permission_modes
├── storage.py           ← generic; sessions table is plugin-agnostic
├── transports/
│   └── base.py          ← TransportAdapter ABC
└── backends/
    ├── base.py          ← BackendPlugin Protocol + AgentLaunchContract
    │                       Protocol + DefaultLaunchContract mixin
    ├── capabilities.py  ← BackendCapabilities (flat compat aggregate)
    │                       + AgentCapabilities + TransportCapabilities
    ├── events.py        ← EventEnvelope (versioned metadata schema)
    ├── registry.py      ← BackendRegistry, get_registry()
    ├── bootstrap.py     ← build_default_registry() — registration entry
    ├── claude_code/
    │   ├── plugin.py         ← agent: launch contract + structured adapter
    │   ├── adapter.py        ← stream-json subprocess driver
    │   ├── transport.py      ← TransportAdapter impl
    │   ├── normalize.py      ← stream-json → EventEnvelope helpers
    │   ├── permission_modes.py
    │   ├── models.py         ← static model alias table
    │   ├── support.py        ← host-side support bundle (thread enumerator)
    │   ├── threads.py        ← local thread enumeration
    │   └── threads_remote.py ← SSH thread enumeration
    ├── claude_tty/          ← claude_code agent over a tty-tail transport
    │   ├── plugin.py         ← composes ClaudeCodePlugin + TmuxPlugin
    │   ├── transport.py      ← tmux-pane input + approval driver
    │   ├── tailer.py         ← Claude transcript tailer
    │   └── normalize.py      ← transcript JSONL → EventEnvelope helpers
    ├── codex/
    │   ├── plugin.py
    │   ├── adapter.py        ← App Server SDK driver
    │   ├── transport.py
    │   ├── event_registry.py ← item/notification → event dispositions
    │   ├── normalize.py      ← payload helpers (ids, outcomes, previews)
    │   └── permission_modes.py
    ├── opencode/
    │   ├── plugin.py
    │   ├── adapter.py        ← server lifecycle, session calls, event stream
    │   ├── sessions.py       ← live state of a session and its subagents
    │   ├── transport.py
    │   ├── normalize.py      ← events and history → Waypoint events
    │   ├── forms.py          ← questions
    │   ├── catalog.py        ← models
    │   ├── client.py         ← HTTP wrapper
    │   └── remote.py         ← SSH launcher
    └── tmux/                 ← generic pane wrapper; drives any agent
        ├── plugin.py         ← no backend literals; dispatches the contract
        ├── adapter.py
        ├── transport.py
        └── normalize.py      ← terminal-text scrape
```

## The two axes

A session's behavior is the product of two independent questions:

- **Which agent?** What CLI/protocol is running — its model catalogue,
  permission-mode vocabulary, thread/fork story, how it pins model and
  effort at launch, how it resumes a thread, how its native conversation
  id is discovered. This is the agent's knowledge and lives on the agent
  plugin.
- **How is it driven?** A structured stream (`claude -p`, the Codex App
  Server, OpenCode's SSE), a transcript tail that is still structured
  (`claude_tty`), or a scraped terminal pane (`tmux`). This is the
  transport's knowledge: whether the channel is
  structured, whether a detached session can be resumed, which control
  knobs apply inline vs. require a restart.

Two plugins can pair the same agent with different transports. `claude_code`
and `claude_tty` are both the **Claude agent**; the first drives it over the
structured stream-json adapter, the second over a tty-tail of the fullscreen
TUI. `claude_tty` therefore *composes* rather than reimplements: it holds a
`ClaudeCodePlugin` instance for agent knowledge and a `TmuxPlugin` instance
for the shared pane-wrapper transport (see
[`claude_tty/plugin.py`](../backend/src/waypoint/backends/claude_tty/plugin.py)).

## The plugin contract

A backend plugin is any object that satisfies the
`waypoint.backends.base.BackendPlugin` Protocol. The full surface lives
in [`backend/src/waypoint/backends/base.py`](../backend/src/waypoint/backends/base.py);
this section walks through it.

### Identity + capabilities (class attributes)

```python
class MyPlugin:
    id: str                     # registry key + storage column value, e.g. "opencode"
    transport_id: str           # storage column value, e.g. "opencode_http"
    label: str                  # human-readable, surfaced in pickers
    capabilities: BackendCapabilities
```

A plugin may also set `default_env: dict[str, str]`, optional env the agent runs
better with. A launch's env is `default_env`, then the SSH target's `remote_env`,
then the session's launch env, then the plugin's required `extra_env`, each
overriding the ones before.

`BackendCapabilities` (frozen model; see
[`capabilities.py`](../backend/src/waypoint/backends/capabilities.py)) is the
single flat descriptor a plugin declares and the API serialises. It is the
**compatibility aggregate** over the agent/transport split: its field set and
order are frozen so `GET /api/backends` stays byte-identical, and it projects
to the two axis models via `split()` / `agent_capabilities()` /
`transport_capabilities()` (and recomposes via `from_split()`). The fields
partition cleanly along the axes below.

#### Agent-axis fields (`AgentCapabilities`)

Properties of the CLI/protocol itself, the same whichever transport drives it.

| Field | Type | What the runtime/frontend does with it |
|-------|------|----------------------------------------|
| `model_source` | `ModelSource` | `STATIC` (Claude — config + alias table), `LIVE_RPC` (Codex — `model/list`), `NONE` (tmux fallback). |
| `permission_modes` | `tuple[PermissionModeSpec, ...]` | Drives the picker, scheduler validation, and the catalog payload. |
| `effort_levels` | `tuple[str, ...]` | Empty tuple means "discovered per-model from the live model list" (Codex). |
| `slash_commands` | `tuple[SlashCommandSpec, ...]` | Frontend slash-suggestion list. |
| `approval_decisions` | `tuple[str, ...]` | Buttons rendered on the structured approval card. |
| `supports_thread_discovery` | `bool` | Enables `GET /api/backends/{id}/threads`. |
| `supports_thread_import` | `bool` | Enables `POST /api/backends/{id}/sessions/import`. |
| `supports_fork` | `bool` | Enables creating a new session from an existing backend thread. |
| `supports_plan_approval` | `bool` | Enables the structured plan-approval flow. |
| `supports_approval_note` | `bool` | Allows the approval response form to send a reviewer note back on decline. |
| `supports_attachments` | `bool` | Enables uploaded attachments in the composer for transports that can deliver paths or native image/file payloads. |
| `supports_custom_cli_args` | `bool` | Allows launch requests and configured targets to pass extra raw CLI arguments to the binary. |
| `supports_config_overrides` | `bool` | Exposes a separate `config_overrides` input wrapped per-agent (Codex's `--config K=V`). |
| `supports_slash_compact` | `bool` | Frontend hint that `/compact` is meaningful for this agent. |
| `supports_terminal_launch_model`, `supports_terminal_launch_effort` | `bool` | Whether `launch_flags` carry the model / the effort, so a terminal (tmux) launch honours the choice; the launch form hides the field when `False`. Default `True`. |
| `cli_binary` | `str \| None` | Default CLI for local launches and tmux fallback; `None` opts out. Override via `plugin_configs.<id>.local_bin` (local) or `ssh_targets[*].plugin_configs.<id>.remote_bin` (per SSH target). |
| `config_dir_env_var` | `str \| None` | The env var that scopes the agent's config/account state (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`). Non-`None` lets the agent host named account profiles and support restart-and-resume account switching — see [`account_profiles.md`](account_profiles.md). |
| `shell_session_env_var` | `str \| None` | For an agent whose sessions share one process: the env var its shell tool sets to the agent's own session id (`OPENCODE_SESSION_ID`). The CLI reads it and asks `GET /api/backends/{id}/shell-sessions/{native_id}` for the Waypoint session, for every command that defaults to the caller's own session; the plugin answers that request through `ShellSessionLookup`. List the variable in `waypointctl`'s `session_env.py` too, so a stack restarted from such a shell does not get it. |
| `target_aliases` | `tuple[str, ...]` | Substrings used to infer this agent from a tmux pane name. |
| `badges` | `dict[str, str]` | UI palette: `{"glyph": "X", "color": "#34d399"}`. |

#### Transport-axis fields (`TransportCapabilities`)

Properties of the channel — how the agent is driven.

| Field | Type | What the runtime/frontend does with it |
|-------|------|----------------------------------------|
| `is_structured` | `bool` | `False` flips the frontend transcript to the heuristic terminal-scrape renderer; `True` enables structured tool-pair cards. |
| `supports_resume` | `bool` | Enables the Resume button on detached sessions (tmux). |
| `supports_reattach_after_exit` | `bool` | `restore_session` can bring an `EXITED`/`ERROR` record back to `STARTING`; gates the reattach endpoint. |
| `supports_terminate` | `bool` | Whether the channel can tear a session down; today every plugin returns `True`. |
| `supports_set_model_inline` | `bool` | Gates the model picker + the `/api/sessions/{id}/model` endpoint. |
| `supports_set_effort_inline` | `bool` | Gates the effort picker. `False` if effort changes need a restart (Claude); the runtime still routes through `apply_effort`. |
| `supports_set_effort_with_restart` | `bool` | Gates effort changes that restart-and-resume between turns instead of applying mid-stream. |
| `supports_set_permission_mode_inline` | `bool` | Gates the permission-mode picker + the `/api/sessions/{id}/mode` endpoint. |
| `supports_set_permission_mode_with_restart` | `bool` | The transport applies a permission-mode change by restarting and resuming the session (claude_tty); the composer asks for confirmation first. |
| `settings_change_interrupts_turn` | `bool` | Frontend hint that applying a model/permission/effort change relaunches the session and interrupts the running turn (claude_tty), so the composer confirms first. |
| `live_terminal` | `bool` | The transport drives the agent in a live terminal pane (a pty): the runtime tails its raw log to scrape state (`_ensure_monitor`) and the frontend can mirror the pane over the terminal websocket. True for the generic `tmux` wrapper only; structured transports (including `claude_tty`, which runs in a pane but is tailed from its transcript) publish to the event stream instead. |
| `has_terminal_pane` | `bool` | The transport exposes a tmux pane the terminal websocket can mirror (`tmux`, `claude_tty`). Panes with no pane are refused by the terminal WS. May be read-only or fixed-size — see the flags below. |
| `terminal_interactive` | `bool` | The pane accepts free-form keyboard input (xterm `onData`), the compose drawer, and mouse forwarding. `True` for `tmux`; `False` for `claude_tty`, whose input surface is the structured chat. |
| `terminal_key_injection` | `bool` | The pane accepts discrete injected input — the key-bar chips (Esc/Enter/arrows/^C) and scroll-wheel events — and the frontend can unlock it per view for typing and mouse input. Implied by `terminal_interactive`; also `True` for `claude_tty` as an escape hatch for driving the TUI through unexpected dialogs and scrolling its history. Gates the frontend key-bar and the WS `input` frame; `input_submit` needs `terminal_interactive`. `interactive: true` on the client's `hello` frame forwards the TUI's mouse-tracking modes for that connection. |
| `terminal_resizable` | `bool` | The pane's dimensions can be driven by the client viewport. `True` for `tmux`; `False` for `claude_tty` (fixed server-side grid managed by the relaunch cycle). |
| `is_fallback_for_managed_launch` | `bool` | Marks the transport the runtime falls back to when a structured agent's adapter isn't ready (or it isn't structured). Exactly one registered plugin sets this — today only `tmux`. |
| `supports_shell_commands` | `bool` | The transport implements `ShellCommands`, so the composer offers shell mode and `POST /api/sessions/{id}/shell` runs a command. |
| `supports_switch_back_in_place` | `bool` | The transport implements `InPlaceSwitchBack`, so it [switches back to the chosen model](#in-place-switch-back-optional) without restarting the agent. |

> Migrating plugins to declare the two halves directly (and a per-axis
> registry) is a later phase. Today plugins declare one flat
> `BackendCapabilities`; the axis models exist as the typed split behind it.

### Built-in capability profiles

The built-in plugins expose the same contract but use different
mechanisms behind it:

| Backend | Agent | Transport | Models | Effort | Permission mode | Threads | Approval notes |
|---------|-------|-----------|--------|--------|-----------------|---------|----------------|
| `claude_code` | Claude | stream-json subprocess | Static catalogue; swaps via CLI control protocol | `low`/`medium`/`high`/`xhigh`; restart-with-resume while idle | Claude catalogue; swaps via control protocol | Discovers/imports Claude transcripts | Yes, on decline |
| `claude_tty` | Claude | fullscreen TUI in tmux, tailed from transcript JSONL | Static catalogue; restart-with-resume, interrupting any running turn; an idle switch back is picked in the TUI | `low`/`medium`/`high`/`xhigh`; restart-with-resume, interrupting any running turn | Claude catalogue; restart-with-resume, interrupting any running turn | Discovers/imports Claude transcripts | No |
| `codex` | Codex | App Server SDK | Live `model/list` RPC | Per-turn flag from live model metadata | Codex catalogue; applied inline | Discovers/imports Codex threads | No |
| `opencode` | OpenCode | 2.x server API (REST + SSE) | Live OpenCode metadata | Model variant, applied inline | OpenCode catalogue; applied inline | Discovers/imports OpenCode sessions | Yes, on decline |
| `tmux` | (wraps any) | generic tmux pane | None | None | None | None | No |

### The agent launch contract

The generic `tmux` pane wrapper drives any agent without knowing which one it
is; the `claude_tty` tty-tail is bound to the Claude agent but reuses the same
machinery. Either way the agent-specific bits of that flow live on the agent as
the `AgentLaunchContract` Protocol (also in
[`base.py`](../backend/src/waypoint/backends/base.py)):

```python
def launch_flags(self, *, model, effort, permission_mode) -> list[str]: ...
def required_launch_flags(self) -> list[str]: ...
def pregenerate_thread_id(self) -> str | None: ...
def resume_args(self, thread_id: str, prior_args: list[str]) -> list[str]: ...
async def conversation_exists(self, thread_id, cwd, launch_target) -> bool: ...
async def capture_thread_id(self, runtime, session_id, cwd, since, launch_target) -> None: ...
```

- `launch_flags` returns the CLI flags that pin model/effort/permission at
  process start, mirroring the structured-launch flag set. Omit flags the CLI
  doesn't accept (Codex has no `--effort`), and set
  `supports_terminal_launch_model` / `supports_terminal_launch_effort` to
  `False` to match.
- `required_launch_flags` returns the single-token flags every launch needs;
  `launch_flags` includes them, and a `tmux` reconnect adds the ones stored
  launch args lack.
- `pregenerate_thread_id` returns an id to pass at launch, or `None`. Claude
  accepts `--session-id <uuid>` so the id is known up front; Codex only
  reveals its id after the first persist, so it returns `None`.
- `resume_args` translates launch args into the CLI's resume form (Claude
  prepends `--resume <id>` and scrubs any prior `--session-id`/`--resume`;
  Codex prepends the `resume <id>` subcommand).
- `conversation_exists` reports whether the agent has persisted the thread to
  disk yet — both Claude and Codex defer the conversation file until first
  input, so resuming a never-written thread would make the CLI exit with "no
  conversation found".
- `capture_thread_id` is the post-launch id discovery for agents whose id only
  appears after the first persist (Codex polls for its
  `rollout-<ts>-<uuid>.jsonl`); a no-op for agents that pregenerate.

Agents satisfy the contract by mixing in `DefaultLaunchContract` and
overriding the methods their CLI actually supports. The defaults are correct
for an agent with no pane-wrapper launch knobs and no resumable thread: no
extra flags, no pregenerated id, verbatim resume args, no on-disk thread to
find. OpenCode overrides only `launch_flags` and `required_launch_flags`. The
generic transport calls `registry.get(session.backend)` and dispatches through
these methods, so `tmux/plugin.py` holds no agent literals: it decides whether
to spawn the post-launch id watcher by asking `pregenerate_thread_id() is
None`, and derives which control values to persist on the `SessionRecord` from
whether `launch_flags` actually pins them.

### Transport view

```python
def transport_view(self, runtime: SessionRuntime) -> TransportAdapter:
    ...
```

Returns the `TransportAdapter` (from `waypoint.transports.base`) that handles
`send_input`, `interrupt`, `terminate`, `respond_to_approval`, and
`terminal_snapshot`. A transport that tails a transcript also overrides
`settle_transcript` (see [Sent files](#sent-files)). Import the transport class
lazily inside the method body — the obvious top-level import path triggers a
circular import via the package's `__init__`.

`send_input(session, text, attachments=None)` takes an optional
`list[ResolvedAttachment]` (a `waypoint.attachments.AttachmentSpec` paired
with its on-disk host path). A backend that sets
`capabilities.supports_attachments` maps these to its native input form:
Claude embeds images as base64 content blocks, Codex sends `localImage`
items, OpenCode sends data-URL files, and tmux (the universal fallback)
appends the host paths to the text via
`waypoint.attachments.append_attachment_paths` so the wrapped CLI reads them.
Non-image files on image-only protocols degrade to the same path append.
Uploads are persisted server-side by `AttachmentStore` under
`settings.attachments_dir`; the runtime resolves the client-supplied ids to
paths before calling the transport, so a backend never trusts a path from the
client. Blobs are stored under their sanitized original filename,
de-duplicated with ` (1)`, ` (2)` … on collision, so the paths appended for
path-based agents stay legible; the server-issued uuid remains the resolution
key and the only token the client ever sends back.

### Lifecycle

```python
def setup(self, runtime: SessionRuntime) -> None: ...
async def shutdown(self, runtime: SessionRuntime) -> None: ...
def register_routes(self, app: FastAPI, context: Any) -> None: ...

async def restore_session(self, runtime, session) -> None: ...
async def create_session(
    self,
    runtime: SessionRuntime,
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
) -> SessionRecord: ...
```

- `setup(runtime)` runs once during `SessionRuntime.__init__`. Build any
  external resources here (Claude resolves its host-side support bundle).
  Log and return on a missing prerequisite. A `setup` that raises marks the
  plugin unavailable.
- `shutdown(runtime)` runs from `SessionRuntime.stop` so the plugin can
  close adapters and drain background state in the order it was brought up.
- `register_routes(app, context)` runs once during `create_app`. Mount
  any backend-specific FastAPI routes here. (Claude needs none: tool
  approval rides the `can_use_tool` control protocol over the CLI's stdio
  stream, not an HTTP webhook.)
- `create_session` owns the spawn flow: write the `SessionRecord`, bring up
  the protocol process, swallow startup errors as `HTTPException(400)`, and
  return the persisted record. The runtime has already validated
  `permission_mode` and resolved `resolved_model` / `resolved_effort`.
- `restore_session` runs at startup for every session that wasn't `EXITED` when
  the runtime stopped, on user-initiated reattach, and after a restart-scoped
  settings change. Use it to reconnect to the protocol process, write the
  session's status, and emit a "session restored" system note. See
  [Startup and restore](#startup-and-restore).

### Startup and restore

No registered plugin can keep the backend from starting or serving. An
entry-point plugin that fails to load is logged and not registered, so a config
naming it is rejected as an unknown backend. Boot restores, the orphaned
one-shot sweep and the [assistant bootstrap](personal_assistant.md#lifecycle)
run in the background. Sessions on a `password` SSH target with no live
connection are left as stored.

A restore depends on the driver's `has_terminal_pane`:

- **No terminal pane** (a native structured adapter). The session shows
  `starting` while it waits its turn in a restore lane and for at most
  `session_restore_timeout_seconds` (default 90) while it restores.
  Requests that drive the agent return `409`. Agent sends, scheduled messages
  and wakes are held until the session can take them, from before a reconnect or
  settings change stops the old process. The same timeout bounds stopping that
  process; a later restart waits for a stop still running, or returns `409`.
  Terminate and delete cancel the restore. A plugin that cannot start some of
  these sessions side by side implements `RestoreLanes.restore_lane`. Boot
  restores with the same lane run one after another, and each one's timeout
  starts with its turn. On an SSH target, once one times out, the rest of its
  lane restore side by side. Codex uses one lane per Codex home on each launch
  target.
- **Terminal pane** (tmux, `claude_tty`). The session keeps its status, and the
  restore is unbounded and cannot be cancelled. A transport's `ready_for_input`
  holds a release back while its pane boots, which `claude_tty` reads from the
  input box. If that does not show within the timeout, the message waits for the
  session's next state change or a manual release.

A restore that raises or times out records "Could not restore this session:
<reason>. Reconnect to try again." A session without a pane becomes `error`, and
messages held for it go out in order after a successful reconnect. An agent or
scheduled send to an exited session that still holds messages reopens it and
goes after them. A held message whose send fails as a restart begins is sent
again, so the agent can receive it twice.

A Codex app-server that exits while it starts or binds its thread is started
once more, unless the session is terminated.

A plugin that raises in `setup`, `transport_view` or `register_routes` is
unavailable, as is a backend or transport no plugin provides. It is logged by
name. Its sessions become `error` with a "Session unavailable" note, requests
that drive them return `503`, and terminate and delete still work. Launch,
import, tmux attach and interface switch refuse it. A session returns to its
earlier status on the first start where the plugin works.

`restore_session` for a session without a pane, and `create_session` for an
assistant without one, must tolerate cancellation, including calls offloaded to
a thread, and release the processes they started. No restore may block the event
loop. Fail at once when the agent's server speaks an incompatible protocol.

### Control surface

Each `apply_*` is only invoked when the matching capability flag is `True`.
Plugins that don't support a knob still need the methods because the protocol
is structurally typed — raise `HTTPException(400)` or no-op as appropriate.

```python
async def apply_permission_mode(self, runtime, session, mode: str) -> None: ...
async def apply_model(self, runtime, session, model: str | None) -> None: ...
async def apply_effort(self, runtime, session, effort: str | None) -> bool: ...
def effort_swap_message(self, effort: str | None) -> str: ...
def validate_permission_mode(self, mode: str | None) -> str | None: ...
```

`apply_effort` returns `True` to ask the runtime to publish a system note
describing the swap (Claude's restart-to-pick-up-new-effort path); return
`False` for silent application (Codex's per-turn flag).

### Discovery

```python
async def list_models(self, runtime, launch_target_id=None, include_hidden=False, account_profile_id=None) -> dict: ...
async def list_threads(self, runtime, launch_target_id=None, account_profile_id=None) -> list[Any]: ...
async def import_thread(self, runtime, request) -> SessionRecord: ...
async def delete_thread(self, runtime, thread_id, launch_target_id=None, account_profile_id=None) -> bool: ...
```

`list_models` returns the same payload shape `/api/backends/{id}/models`
serves to the frontend (`{models, default_model_id, default_model_label,
default_effort, supports_free_text, effort_levels}`). `effort_levels` is the
agent's full effort vocabulary; the frontend offers it as the effort options
for a selected model whose `supported_efforts` is `null` (see below).
`list_threads` returns plugin-specific summary objects; the API serialises via
`model_dump`.

A thread that a Waypoint session uses is not deleted. An agent whose threads
can continue one another's history implements `ThreadContinuations`
(`continuing_threads`), and a thread that another one continues is not deleted
either. A `ThreadCheckError`, raised when not every record can be read, refuses
the delete too. A refusal answers 409 with `detail`, a sentence that clients
show as it is, and `session_id`, the one session in the way, else `null`. The
sentence names a thread by its session's title, else by the title
`list_threads` gives it, else by its id; an archived thread with no session is
not named. `ContinuedTranscripts`
(`earlier_transcripts`) names the files a thread's history continues: an
account-profile switch requires them in the target, and `copy_thread_on_switch`
copies them. Codex implements both.

Each model entry (`BackendModelOption`) carries a three-state
`supported_efforts`: `null` (the default) means efforts are unknown, so the
picker offers `effort_levels` and forwards the chosen level to the CLI
unvalidated; `[]` means the model has no effort knob (any effort is rejected);
an explicit list is the accepted set (membership enforced). `equivalent_ids` lists
other ids that pick the same model, none of them another entry's `id`: a saved
selection is looked up by `id`, then by `equivalent_ids`.

The optional `account_profile_id` scopes this session-less discovery to a named
account profile: the runtime resolves it to the profile's config-dir env via
`runtime.discovery_env(backend, launch_target, account_profile_id)` — the
read-side mirror of the launch overlay — and each plugin derives its own config
dir from that env with `config_dir_for(self.capabilities, env)`, so a listing,
import, or delete resolves the same store a session launched under that profile
would. `import_thread` reads it off `request` (the runtime has already applied
the profile env into `request.launch_env` before dispatch). `None` is the
process default (back-compat). Resolution is generic — no per-backend branching
in `runtime.py`/`api.py`; an agent without a `config_dir_env_var` rejects a
non-`None` profile with 400, matching launch. Claude's model catalogue is static
so scoping is a no-op there; Codex's is a live per-account RPC that runs under
the resolved env. Remote (SSH launch target) profile scoping is not yet wired —
the remote branches read the target's default store (see
[`account_profiles.md`](account_profiles.md)).

#### Model catalogue (Claude)

Claude has no runtime `model/list` RPC (Codex does), so its catalogue is static
config in `backends/claude_code/models.py`, gated on the detected CLI version.
Two `waypoint.yaml` keys shape it (both honored identically by `claude_code` and
`claude_tty`, the two transports of the Claude agent):

- **`extra_models`** — *appends* custom `BackendModelOption` entries to the
  built-in catalogue while keeping the CLI-version gate. An entry whose `id`
  matches a built-in replaces it in place (relabel / re-effort); a new `X[1m]`
  goes right after `X`, other new ids append in declared order, and a collision
  logs one line at config load. Use
  it to surface a gateway-served `--model` id (e.g. `kimi-k3[1m]`) as a picker
  option. `default_model_id` may point at an extra id.
- **`models`** — *replaces* the whole catalogue and opts out of the version
  gate (`version` becomes `None`); you redeclare every built-in you still want,
  and they lose version-aware effort labels. `extra_models` still appends on top
  of an explicit `models` list.

Leave a custom model's `supported_efforts` unset to offer `effort_levels` in the
picker and forward the level unvalidated; set an explicit list to enforce it, or
`[]` for a model with no effort knob. `supported_efforts` is the ladder Waypoint
offers and enforces — the CLI accepts `--effort` for every model, so a narrower
list only narrows Waypoint. Setting neither catalogue key leaves behavior
unchanged; the CLI `waypoint launch --model <id>` free-text passthrough still
warns without blocking, and the merged catalogue is what the frontend pickers and
`waypoint models` show.

The catalogue is ordered by family, newest first. Alongside the current aliases it
pins the previous and legacy models the CLI still runs: `claude-opus-5-5` down to
`claude-opus-4-5`, `claude-sonnet-5-5` down to `claude-sonnet-4-5`,
`claude-fable-5-1` / `claude-fable-5`, and `claude-haiku-4-5`, which takes no effort
level.
Pins use full model names; the CLI's short picker keys (`opus48`, …) are internal
and rejected by `--model`. Models the CLI remaps to the latest (`claude-opus-4-1`)
or has retired (`claude-3-5-haiku`) are absent, so a picker entry never runs as a
different model than it names. Reachability is a runtime property: the
remap/retirement table is fetched from the server, so a pinned model can start
remapping without a CLI upgrade.

**1M context.** Opus 4.7 and later, Sonnet 5 and later, Fable and Haiku 5.5 run a
1M window with or without `[1m]`, and each is listed once, without the suffix.
Opus 4.6, Sonnet 4.6 and Sonnet 4.5 count as 200K, or 1M with `[1m]`, so each has
a `[1m]` entry after it. Opus 4.5 and Haiku 4.5 run 200K. A `claude-<family>-*` id
with no readable version, or one newer than the catalogue, counts as 1M. Bedrock,
Vertex and release-dated spellings read the same way. A custom id that names a
family counts as 200K, or 1M with `[1m]`; an id that names none has no window
until its entry sets `context_window`.

Each option's `equivalent_ids` lists the other ids that pick its model: with and
without a `[1m]` that changes nothing, and for a family alias the full id it runs.
An id with its own entry stays with that entry. A preset, session or
`default_model_id` saved as `opus[1m]` selects `opus` and keeps the id it was saved
with. An entry's `context_window` applies to its equivalent ids too.

Waypoint reads 1M for a session that runs 200K in these cases:

- Claude Code before `2.1.287` on Bedrock, Vertex, Foundry or a gateway, on a 1M
  model picked without `[1m]`. An `extra_models` entry with id `opus[1m]` offers the
  suffixed pick.
- `CLAUDE_CODE_DISABLE_1M_CONTEXT` is set.
- A `claude_code` (structured) session whose family alias runs an older 200K model
  (an old CLI, or a provider such as Foundry).

Claude Code `2.1.354` and later resolve `opus` to Opus 5.6 and `sonnet` to Sonnet 5.6,
and `2.1.293` and later resolve `haiku` to Haiku 5.5, each with medium default effort.
Through a Claude apps gateway, `opus` and `sonnet` run 5.5. Claude Code `2.1.321`
and later resolve `fable` to Fable 5.2 with medium default effort; builds `2.1.257`
through `2.1.320` use Fable 5.1 with high default effort. The catalogue keeps
Fable 5.1 available through its full model id.

Each release that moves an alias to a new model is an epoch boundary. A CLI older
than the boundary sees the alias under the model it resolves to there (below
`2.1.284`, `sonnet` is Sonnet 5), so the epoch relabels the alias, restores that
model's effort ladder and default, and drops the pin the alias duplicates. Epochs
apply cumulatively, and an older offering keeps the current order; below `2.1.197`,
where `sonnet` is Sonnet 4.6, it also has `sonnet[1m]`. An `extra_models` entry
reusing a pinned id replaces it in place on the current epoch, and appends on an
epoch that already dropped it — reintroducing the duplicate label if it reuses the
alias's label. The override line logs either way, since collision detection reads
the ungated built-in ids.

`import_thread` adopts an externally-created native thread into a brand-new
session. When the import request's `import_history` flag is set (it defaults to
`True` on every backend's import-request schema), the plugin also **replays the
thread's prior conversation into the new session's transcript** so an imported
thread reads as continuous rather than starting empty. The plugin does this by
reading the native history (Claude's `~/.claude/projects` transcript JSONL,
Codex's `thread_read(include_turns=True)`, OpenCode's `GET /api/session/{id}/message`)
and converting each record into `EventRecord`s, then calling
`runtime.seed_thread_history(session_id, reader, enabled=request.import_history)`
after `create_session` and before the "Imported…" system note. Two caveats make
this a purpose-built converter rather than a call into the live `normalize.py`:
the live normalizers **suppress user turns** (they arrive at the input boundary
live) and **delta-streamed assistant text** (no snapshot equivalent), so the
converter must re-add both from the historical snapshot; and Codex tool metadata
lives in the adapter, not the normalizer, so its converter reproduces the full
`item_id`/`item_type`/`tool_name`/`payload.item` envelope and synthesizes the
tool_call+tool_result pair. `seed_thread_history` swallows read/convert failures
and degrades to a plain resume with a note, so history import never blocks the
import. The generic `tmux`-wrapper import path does not seed history today.

### Slash routing & per-event hooks

```python
async def maybe_handle_input(self, runtime, session, request) -> SessionRecord | None: ...
async def answer_question(self, runtime, session, answer, tool_use_id, answers) -> SessionRecord: ...
async def approve_plan(self, runtime, session, plan_item_id, decision, text) -> SessionRecord: ...
async def post_approval(self, runtime, session) -> None: ...
```

- `maybe_handle_input` runs first on every structured input. Return `None` to
  forward to the transport; return a populated `SessionRecord` to
  short-circuit (Codex's `/compact` slash routes through the
  `thread/compact/start` RPC instead of stdin).
- `answer_question` handles the AskUserQuestion tool. Plugins that don't
  support it raise `HTTPException(400)`.
- `approve_plan` applies a plan-approval decision; `post_approval` runs after
  any structured approval response (Claude syncs the permission-mode pill when
  an ExitPlanMode approval flips the mode out of "plan").

### Pending questions and cancellation (optional)

An agent whose AskUserQuestion requests can be answered through Waypoint
implements the `QuestionLifecycle` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py):

```python
question_parks_turn: bool
def question_liveness(self, runtime, session, tool_use_ids) -> dict[str, QuestionLiveness]: ...
async def decline_question(self, runtime, session, tool_use_id) -> QuestionDecline: ...
```

Durable events are the question state: an `AskUserQuestion` tool_call stays
open until a correlated `tool_result`, an `ask_user_question_answer` user event,
or an `ask_user_question_cancelled` / `ask_user_question_closed` system note
carrying its `tool_use_id` resolves it (markers in
[`questions.py`](../backend/src/waypoint/questions.py)). The runtime's
`PendingQuestionTracker`
([`pending_questions.py`](../backend/src/waypoint/pending_questions.py)) turns
the open calls into the session's `pending_questions` snapshot (tail `/events`
page and websocket) and asks the plugin how live each one is:

- `ACTIONABLE` — the agent can take an answer or a cancel now.
- `STARTING` — asked, but the agent cannot accept the reply yet.
- `UNAVAILABLE` — not reachable now (detached pane, adapter not restored); may
  become actionable again.
- `CLOSED` — the provider ended the request. The tracker records an
  `ask_user_question_closed` note.

`decline_question` declines exactly one request with the provider and reports
the outcome: `TURN_RESUMES` (the asking turn continues), `TURN_ENDS` (the
asking turn ends, and its events set the status), `AGENT_IDLE` (the agent no
longer waits on it and runs no turn for it), `MISSING`, or `FAILED`. The tracker
serializes the cancel, records the cancellation or closure, and settles the
session status; on `FAILED` it records nothing. `answer_question` holds
`runtime.questions.operation(session_id, tool_use_id)` from provider delivery
until the answer event is persisted; a concurrent operation on the same request
gets a 409. Provider-originated endings must carry the request id (OpenCode's
`form.replied` / `form.cancelled` normalize to correlated closure notes).
Without the protocol the tracker closes the session's open questions and
rejects cancels.

A question whose input carries `optionsOnly: true` is answered by one of its
labels alone: clients offer no free-text answer, and the plugin refuses one. Text
an answer makes the agent hand back unsent goes to
`runtime.questions.hand_back(session_id, text)`, and the answer response returns
it as `returned_input`.

An agent that keeps working after it asks gets a stand-in card instead of a
parked request: its plugin delivers the answer as an ordinary message and
records it with `runtime.questions.record_answer` inside the operation, and its
`decline_question` sends nothing and returns `AGENT_IDLE`. `claude_tty` (for
`AskUserQuestion` popups) and Codex work this way and declare
`question_parks_turn = False`; Codex's `request_user_input_async` mapping lives
in [`codex/questions.py`](../backend/src/waypoint/backends/codex/questions.py).

An `IDLE` written through the adapter-event sink, `_record_system_event`, or
`update_session_fields` is stored as `WAITING_INPUT` while any `ACTIONABLE`
question is open. A normalizer reports a turn's end as `IDLE` and leaves the
settling to the runtime. A plugin whose agent replaces its conversation
(`claude_tty` after `/clear`) closes the old conversation's questions with
`runtime.questions.close_open`.

A plugin declares `question_parks_turn` true when the agent's turn blocks on an
open question (claude_code, OpenCode). A card that blocks the turn of an agent
declaring it false sets `parks_turn` in its event metadata, as a `claude_tty`
safeguard dialog's does. For a stand-in agent with no pending approval and no
such card open, a settled wait also sets the session's `awaiting_answer`: the
turn ended and the session is safe to message. A status change or an approval
request clears it; a plugin rolling a status back after a failed send uses
`storage.restore_status`.

### Refusal codes

A refusal that a person can act on is raised as
[`RefusalError`](../backend/src/waypoint/refusals.py), an `HTTPException` whose
response carries a `code` beside `detail`, and `session_id` or
`launch_target_id` where there is one to go to:

| `code` | The client |
| --- | --- |
| `request-closed` | says the question or approval is gone |
| `request-in-terminal` | offers the terminal |
| `waiting-on-dialog` | offers the request the session waits on |
| `ssh-master-required` | asks for the target's password, connects and sends again |

Word `detail` as a sentence: clients show it for `request-in-terminal` and
`waiting-on-dialog`.

### Approval requests and plans

Tool approvals and plan approvals reach the human as `APPROVAL_REQUEST` events
and appear in the cross-session [pending-asks feed](pending_asks.md). The feed
reads only the backend-neutral parts:

- `metadata["interaction"]` — the `InteractionEnvelope` with `kind` (`approval`
  or `plan_approval`), `request_id`, `title`, and `body`. `request_id` is the
  id the approve endpoint takes, and equals the id a transport reports from
  `pending_approval_ids`. A `plan_approval` envelope carries the whole plan in
  `body`; one with an empty body is listed as a plain approval.
- `metadata["tool_name"]` / `metadata["tool_input"]`, both optional.
- `metadata["summary"]`, optional: the call's [summary](#call-summaries).
- `metadata["dialog_notes"]`, optional, on a tool approval: a list of strings the
  agent's prompt says besides the call.
- `metadata["call_verified"]`, `metadata["tool_use_id"]` and
  `metadata["subagent"]`, set by a transport that reads dialogs off a screen
  ([call verification](pending_asks.md#call-verification)). Its replies must
  check the screen still shows the request before pressing a key.
- The resolution notes `open_approval_requests`
  ([`approvals.py`](../backend/src/waypoint/backends/approvals.py)) understands:
  a system note whose method is `approval.invalidated`, or whose text contains
  "Approval response sent" or "Approval timed out", carrying the `approval_id`.

A structured transport overrides `pending_approval_ids(session)` to return the
ids of the tool approvals its provider is waiting on (the default is empty). The
feed lists an approval request only while its id is in that tuple, so requests
left open in the transcript by a terminate or a restart are not offered for an
answer.

When what a session can answer changes without any event recording it (claude_tty
adopting a dialog already open in the pane, OpenCode reseeding its questions
after a restart), call `runtime.asks.mark_dirty(session_id)` so the feed
re-derives that session.

### Plan approval lifecycle (optional)

An agent that decides plans through `approve_plan` implements the
`PlanApprovalLifecycle` protocol in
[`base.py`](../backend/src/waypoint/backends/base.py).
`pending_plan_approval(runtime, session)` returns the plan awaiting a decision as
a `PendingPlanApproval`, or `None`; implementations check cheap gates (the
permission mode) before reading events. The feed lists the plan with
`resolve_via: "approve_plan"`, so the client answers through
`POST /api/sessions/{id}/approve-plan` with `plan_item_id` set to `plan_id`.
`affects_plan_approval(event)` is a pure test of which events (a plan item, a
recorded decision) can change the result; the feed calls it for every event of a
tracked session. Codex implements the protocol in `backends/codex/plugin.py`.

### Task notifications (optional)

A background task's lifecycle — a subagent finishing, a monitor firing, a
background command exiting — renders as a task card. Build a `TaskNotification`
and pass it to `task_notification_event`
([`task_notifications.py`](../backend/src/waypoint/backends/task_notifications.py)),
which returns the event's `(text, metadata)`.

Bodies longer than 4 KiB are cut to a preview, and the full text is saved as a
pinned session attachment unless `no_spill_reason` is set, which the card shows
instead. Live paths spill only when `task_output_capture_enabled` is on; history
import never spills. Keep the card `id` stable across live and import so a
replay does not duplicate it.

Claude maps its `<task-notification>` records onto the contract, and messages
from another Claude session or agent (`<cross-session-message>`,
`<agent-message>`) onto `message` cards labeled with the sender; a delivered
message sets `RUNNING`. A subagent hand-back's report goes on its `agent` card.

Codex maps `subAgentActivity`: `started` and `interacted` become `Subagent` tool
entries, and `completed` and `interrupted` become `agent` cards whose report is
read from the subagent's own thread
([`codex/subagents.py`](../backend/src/waypoint/backends/codex/subagents.py)).

### Terminal appearance (optional)

A terminal pane is a host for an opaque TUI, so its light/dark surface should
follow the *agent's own theme*, not Waypoint's app theme toggle. An agent opts
into this by implementing the `TerminalAppearanceResolving` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py):

```python
async def terminal_appearance(self, runtime, session) -> TerminalAppearance: ...
```

It is a `@runtime_checkable` optional protocol, **not** a `BackendCapabilities`
field: the answer is per-session and profile-scoped (it varies with the account
profile's config dir and the user's native theme preference, and changes after a
`/theme` swap), so it cannot live on the immutable capability descriptor. The
terminal websocket narrows to the protocol with `isinstance` and asks the
resolved plugin for the surface before it seeds the pane; a plugin that does not
implement it — or a resolved `UNKNOWN` — keeps the existing dark default. The
enum is `LIGHT`/`DARK`/`UNKNOWN`; only the first two ever reach the wire.

Resolution must read only the session's profile-scoped config, never mutate the
agent's preference, and degrade to `UNKNOWN` (never raise) on anything missing,
malformed, unreadable, or remote-unreachable. Claude implements it in
[`claude_code/terminal_theme.py`](../backend/src/waypoint/backends/claude_code/terminal_theme.py),
a stdlib-only classifier that doubles as the SSH remote probe so local and
remote resolution share one implementation. `claude_tty` delegates to its
composed Claude agent, and the generic `tmux` wrapper delegates to its inner
agent through the same protocol — so a new agent (Codex, OpenCode) gains
terminal theme sync by implementing `terminal_appearance` alone, with no change
to the wrapper, the websocket, or the frontend.

### Typed pane input (optional)

An agent whose TUI treats pasted text differently from typed text implements
the `PaneTypedInput` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py):

```python
def pane_typing_spec(self) -> PaneTypingSpec: ...
```

The tmux transport and the Terminal compose drawer type its messages as
keystrokes, in pieces of at most `max_event_units` UTF-16 units separated by
`event_separator`, and paste image attachment paths last so the TUI loads them
as images. Other agents receive multi-line messages as a bracketed paste.
Claude implements it because Claude Code frames pasted text to the model as
untrusted `<pasted_content>`;
[`claude_code/pane_input.py`](../backend/src/waypoint/backends/claude_code/pane_input.py)
records the TUI behavior its spec relies on. `claude_tty` delegates to its
composed Claude agent.

### Pane composer reading (optional)

An agent that can tell from a `capture-pane` snapshot whether its composer holds
a typed, unsent message implements the `PaneComposerReading` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py):

```python
def pane_composer_holds_input(self, pane_text: str) -> bool: ...
```

Resume on a tmux or `claude_tty` pane presses Enter; when the pre-Enter
snapshot holds a typed message, the runtime marks the session `running`. On tmux
the agent plugin reads the snapshot: `pane_composer_holds_input` for a typed
message and `pane_shows_blocking_dialog` for a dialog. Without the former, resume
leaves the status to the transport. Claude implements both. Resume refuses with
`InputBlockedError` (409) while the snapshot shows a blocking dialog, or, for an
agent that reads its [input box](#pane-input-box-optional), while the pane shows
no message box. `claude_tty` has its own resume, which reads the Claude pane
directly and also refuses while the composer is not drawn.

### Pane input box (optional)

An agent says where its terminal input box is with the `PaneInputBoxReading`
protocol from [`base.py`](../backend/src/waypoint/backends/base.py):

```python
def pane_input_box(self, view: PaneView) -> InputBox | None: ...
def confirm_pane_submit(self, pane_text: str, sent_text: str) -> bool: ...
```

`view` holds the pane's visible rows, with their escape sequences, and its
terminal cursor. The tmux transport types into such a pane, and presses `Enter`,
only while `pane_input_box` returns the message box (or the shell box, for the
`Enter` that submits a `!` command). Anything else counts as a dialog: a send, an
approval decision and a resume raise `InputBlockedError` with nothing typed, and
a held message waits.

A send that finds no box keeps looking. A drawn screen that hides the cursor
counts as a dialog after about a second. A screen that shows the cursor, as a
dialog's text field does, and a screen of at most one line, as a launching agent
draws, get 15 seconds to show the box. Codex and OpenCode implement the protocol;
[`codex/pane.py`](../backend/src/waypoint/backends/codex/pane.py) and
[`opencode/pane.py`](../backend/src/waypoint/backends/opencode/pane.py) say what
each reads, and `backend/tests/fixtures/pane_input/` holds their screens.

### Context compaction (optional)

A [context watch](context-watch.md) compacts a session by sending its agent's
compaction command, so an agent opts in with the `ContextCompaction` protocol
from [`base.py`](../backend/src/waypoint/backends/base.py):

```python
compact_command: str                  # the message that starts a compaction, e.g. "/compact"
compaction_note: str                  # what the transcript note of an ended compaction starts with
self_compact_allow_rule: str | None   # the permission rule for a session's own self-compact command
compact_takes_focus: bool             # whether text after the command says what the summary keeps
```

They are class attributes on the agent plugin, so one declaration covers
every transport the agent runs over. `self_compact_allow_rule` is a template with
`{command}` for the command, or `None` for an agent without permission rules. An
agent without the protocol cannot be compacted by a watch: `compact` refuses it.

How a transport takes the command is the transport's `compaction` attribute, a
`CompactionTransport` from
[`transports/base.py`](../backend/src/waypoint/transports/base.py):

- `queues_during_turn`: the transport holds `/compact` until the running turn
  ends, so a watch sends it at once. Otherwise the watch waits for an idle
  target.
- `quiet_seconds`: how long an idle target must have been quiet before `/compact`
  (or the grounding of a grounding-only pair) goes out.
- `settle_seconds`: how long after the compaction ends before the grounding goes
  out.

The defaults are 30 s quiet and 5 s settle. `claude_cli` and `claude_tty` queue;
`codex_app_server` uses 2 s and 2 s, `opencode_http` 5 s and 5 s. `tmux` sets
`compaction = None`: its pane has no idle signal a watch can trust, so a watch
never compacts it. Shared code reads both through
`context_watch/capabilities.py` and never names a backend.

### Forking part of a conversation (optional)

`POST /api/sessions/{id}/fork` copies the whole conversation, or the part between
an optional `start` and `end`.

| `start` | The fork's agent starts with |
|---------|------------------------------|
| `{"kind": "compaction"}` | What the last compaction left: its summary, the messages it kept, and what followed. |
| `{"kind": "message", "sequence": n}` | The turn that holds event `n` and what followed. A start after the first turn leaves out the model's reasoning. |
| `{"kind": "summary", "focus": "..."}` | A summary of everything up to the end, made for the fork by the agent's compaction command. |
| `{"kind": "nothing"}` | None of the conversation. It takes no `end`. |

| `end` | The fork's agent knows nothing after |
|-------|--------------------------------------|
| `{"kind": "through", "sequence": n}` | The turn that holds event `n`. |
| `{"kind": "before", "sequence": n}` | The turn before the one that holds event `n`. Before the first turn that is nothing, as with a `start` of `nothing`. |
| `{"kind": "compaction"}` | The last compaction. |

A start at the compaction or a message takes an end at or after it. A start at a
message also takes no compaction between them, and no `compaction` end. A fork of
`nothing` is a clone with a fork's title and origin note; it needs no
`ForkPoints`.

Some messages cannot start or end a fork: those the agent's conversation does
not hold, such as one from before a `/clear`, and, in a session whose page starts
at a compaction, those up to the compaction.

`GET /api/sessions/{id}/fork-options` says what the session offers: `messages`
(a message can start and end the fork, from `from_sequence` on), `compaction`
(when the last one ran, and whether a fork can end there as well as start there)
and `summary` (whether it takes a focus). Ask before sending a point: a server
without this route ignores `start` and `end` and forks everything.

A transport opts in by implementing `ForkPoints` from
[`base.py`](../backend/src/waypoint/backends/base.py):

- `fork_options(runtime, session)`: what can be chosen. It is cheap enough for a
  menu to ask, and starts no agent.
- `plan_fork(runtime, session, start, end)`: the source events the fork takes and
  the agent's own cut, as a `ForkPlan`, before anything is made. A point it
  cannot honour is a 409 that names it, never a whole fork.
- `compaction_summary(runtime, session)`: the last compaction's summary, and
  whether it kept messages too, as a `CompactionSummary`.

`fork_session(..., plan)` then makes the agent's conversation hold what `plan`
says, and removes what it made if it fails.

For `plan_fork`:

1. Read the agent's record into `AgentTurn`s: the ids its events carry, the
   prompts, and which turns are compactions; and its last compaction into a
   `CompactionPoint`. Where the agent hears of part of a turn only in a later
   one, or never, name that part's ids in `told_later` and the turn that tells it
   in `told_in`; and name a turn's `replies` where the agent's copy of a
   conversation can carry other ids than the events made of it.
2. Place the session's events with `map_events`. Pass the agent's compaction
   command and note as `compaction=CompactionCommand(command, note)`, which
   places those two events in the compaction's turn;
   `runtime.storage.conversation_from(session.id)` as `conversation_from`; and
   `carried=True` where the agent was given what stands before it.
3. Get the kept events and turns from `plan_turns`, with the last compaction as
   `compaction`, the turns any ran in as `compacted`, and
   `running=turn_running(session)`. It refuses a point that cannot be honoured.
4. Set the plan's `cut` from the `TurnPlan`'s `first` and `last` turns, in the
   form `fork_session` reads. Cut at the end of the record as read where nothing
   else ends the fork, since more may be written before the copy.

In `fork_session`, make the agent's conversation, create the session, then call
`runtime.clone_transcript(source.id, new_session_id, plan)` and
`runtime.record_fork_note(new_session_id, source, default_note, plan)`. Call
`runtime.storage.set_conversation_from` where what was copied in belongs to no
turn of the new conversation, and where a session moves to another conversation.

A cut falls between whole turns, or at a compaction.
[`fork_points.py`](../backend/src/waypoint/fork_points.py) places the session's
events on the agent's turns for every transport: by id, then the human's
messages by their text in order, and the rest with their neighbours. The fork's
events, attachments and structured log stop at the same place, and its raw log
starts empty. Held and scheduled messages and context usage are not copied, and
the files in the folder stay as they are.

A fork from the beginning shows the history to its end, then a note naming
where it stops. A fork from a message shows a note, then the turns it starts
with. A fork from the compaction shows a note, the summary, then the messages
the compaction kept and what followed. Where a compaction also kept messages
that the fork's page does not show, the summary's note carries `keeps_more`, and
its card says so.

A start at a message copies the agent's own record. One not in the form Waypoint
reads is refused, with an error that says a newer agent may have changed it.

- Claude, on both interfaces, resumes a copy of the transcript under a new thread
  id: its first bytes for an end, from a later byte for a start, without the
  thinking blocks, which the model ties to what came before them. A fork of
  everything resumes the whole transcript.
- Codex ends a fork at a turn with `thread/fork` `lastTurnId`, or at a
  compaction that ended its turn, from Codex 0.143.0. An older one, as
  `local_bin` or an SSH host can run, forks only the whole thread, so it offers
  no end, and no start at a message. A start at a later turn makes a new thread
  and gives it the rollout's items with `thread/inject_items`, without reasoning
  and Codex's own context. What was copied in belongs to no turn, so a fork of
  that fork cannot start or end at one of those messages. It keeps them unless it
  starts at a message, and an end before its first turn keeps them alone. From
  0.177, the rollout of a thread's own fork holds only what follows and names the
  thread it continues, so a copy follows that chain.
- OpenCode forks before the message that follows the end, and ends a fork at a
  compaction that ended its turn. A start at a later turn imports the session's
  export (`/api/experimental/session`) from there, under new ids and without
  reasoning parts, and reads it back before it is kept. Its copies have new
  message ids, which the copied events take. OpenCode passes a `!` command's
  result to the model with its next request, so a fork cut before that leaves
  the command off its page.

A new summary is offered where the transport implements `ForkPoints`, the agent
implements `ContextCompaction` and the transport's `compaction` is set, with a
focus where `compact_takes_focus`. It is read back with `compaction_summary`.
The fork holds the source's conversation up to the end and none of its events,
is sent the compaction command, and notes the summary once it has compacted, or
why there is none. A backend restart in between leaves that note out. The origin
note carries `summary_coming` in its metadata, and the summary's note
`kept_through`, the sequence no later fork is cut at or before.

### Shell commands (optional)

A transport that can run a shell command for the human, as the agent's own UI
does for `!`, implements the `ShellCommands` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py) and sets
`supports_shell_commands`:

```python
async def run_shell_command(self, session: SessionRecord, command: str) -> None: ...
```

It runs the command in the session's folder and returns once the agent has
accepted it, not when the command ends. The runtime narrows with
`isinstance(runtime.transport_for(session), ShellCommands)`, never by backend
id. `POST /api/sessions/{id}/shell` (`{"command": "..."}`, the same as
`waypoint sessions shell`) answers 409 for a session whose transport lacks the
protocol, and raises the transport's own `HTTPException` where the agent cannot
take a command now. A transport that sent the command but knows the agent's
stream will not, or may not, show it raises `ShellOutputUnavailable`: the call
succeeds, and the runtime notes it. An exited session is reattached as `/input`
does.

`/input` and `/shell` take an optional `client_id`, an id the sender makes up.
The runtime records it on the `user_input` event before it hands the message
over, and sends a repeat of one in flight or delivered only once while the
backend runs (`request_once.py`). The record alone does not show delivery: a
`Message not delivered: <reason>` note names its sequence in
`metadata.not_delivered`, and a `Command not run` note in
`metadata.user_shell_refused`. A message the agent's plugin takes over records no
`client_id`.

A request with `sender_session_id` (the CLI stamps the caller's session id) is
delivered through the held queue as an agent's message is, with a held record
that has `shell` set and the command as its `text`: Focus, a dialog or a restore
hold it, and a release delivers it as a command. The message the runtime records
then carries `sender_session_id` and `sender_title`. A held command whose session
has stopped running commands is dropped with a `Command not run` note. A request
with no sender is the human's and runs at once.

The agent's own stream shows the command and its output. The transport never
records them; its normalizer turns them into one `tool_call` and `tool_result`
pair, built with `user_shell_call` and `user_shell_result` from
[`events.py`](../backend/src/waypoint/backends/events.py):

- `metadata.tool_name` is `UserShell`, the one marker of a command that is the
  human's. `item_type` is `user_shell`.
- The call's text is `$ command` and `tool_input` holds `{command}`, and `cwd`
  where the agent reports one. The result's text is the output alone. Its
  `metadata.ended` closes the command; a piece of streamed output carries none.
  It carries `is_error`, `exit_code` and `duration_ms` where the agent reports
  them. Without `is_error` (Claude's terminal reports no outcome) a client shows
  the command finished, with no mark of success or failure.
- The pair's `item_id` is the agent's own id for the command (Claude's
  `<bash-input>` record uuid, Codex's item id, OpenCode's shell id), so a live
  stream, a replay and a history import give the same pair.

The runtime also records the command as a `user_input` `!command` message with
`metadata.user_shell` (and the request's `client_id`, where it sent one) before
it calls the transport, so the clients show it at
once, waiting for the agent. When the transport refuses or fails, a system note
`Command not run: <detail>` follows with `metadata.user_shell_refused` set to
the message's sequence. After `ShellOutputUnavailable` the note is
`Command sent: <detail>` with `metadata.user_shell_unseen` set to it instead.

Clients fold a `!command` message into the first later pair of the same command,
so a command shows once: a marked message first, then a plain one, which a
Claude terminal runs as a command and other agents take as text. A message a
`user_shell_refused` or `user_shell_unseen` note names never claims a pair.

How each agent takes a command:

- `claude_tty` types `!command` into the TUI. Claude records `<bash-input>` when
  the command starts and `<bash-stdout>` and `<bash-stderr>` when it ends, with
  the input record as `parentUuid`; they carry no exit status. During a turn the
  TUI queues the command until the turn ends, and the model replies after each
  one.
- `codex_app_server` sends `thread/shellCommand`. On an idle thread the server
  opens its own turn, which the transport adopts as it does a compaction's. During
  a turn the command runs at once inside it. While an approval or a compaction
  holds the reader the transport answers 409, and a command that neither a new
  turn nor the running turn shows within 10 s raises `ShellOutputUnavailable`.
- `opencode_http` posts to the session's `shell` route, which answers when the
  command exits. The transport waits for `session.shell.started`, leaves the
  request running and returns; its output arrives with `session.shell.ended`.
  A command sent during a turn runs at once. If `session.shell.started` does
  not arrive within 15 s the request keeps running and the transport raises
  `ShellOutputUnavailable`.

`claude_cli` and `tmux` do not offer it: a leading `!` goes with the rest of the
message, and in a tmux pane the agent's own UI may run it. No transport supports
stdin to the command. A command sent to an idle Codex session is the turn the
server opened, so interrupting the session stops it; the other transports have no
stop control. Usage telemetry leaves out `UserShell` pairs and the marked
`!command` message.

### In-place switch back (optional)

A transport that can put a session back on its chosen model without restarting
the agent, after the agent switched models by itself, implements the
`InPlaceSwitchBack` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py) and sets
`supports_switch_back_in_place`:

```python
async def switch_back_in_place(self, session: SessionRecord) -> SwitchBackOutcome: ...
```

It returns `SWITCHED` once the session runs `session.model` again, with
`fallback_model` cleared and a note in the transcript, `NOT_READY` where it sent
nothing, and `FAILED` where it sent keys without picking the model. The runtime
calls it for a pick of the chosen model while `fallback_model` is set, and
after either of the other two applies the pick as any other model change.

`POST /api/sessions/{id}/model` with `"allow_restart": false` answers `409`
`restart-required` where the change would restart the session. The apps send a
switch back that way and restart only after the human agrees; the CLI restarts
only with `--restart`.

### Submit confirmation

A transport that can tell typed input was not submitted raises
`InputNotSubmittedError` (409) from `send_input`, with a `Leftover` saying what
the send left of its message: `LEFT` (typed, and maybe still in the input),
`REMOVED` (typed, then deleted) or `ALREADY_THERE` (not typed, as the input holds
it). While the input holds another send's text it types nothing and raises the
subclass `InputOccupiedError`. Its `holds_unsubmitted_input` reports text an
earlier send left, and it passes each line the agent takes from its input to
`runtime.held.drop_submitted`, which drops a held wake with that text, or an
unsent message without attachments whose text a send left in the input.

An agent send that raises either error is not held; the error reaches the sender.
A scheduled message or wake refused with `InputOccupiedError` is held until the
input clears and the session is idle, and a released message refused with it stays
as it was. A held message, scheduled message or wake that raises the base error is
kept with `hold_reason: "unsent"` until the human releases it; a later automatic
wake also revives an unsent wake. Held messages and wakes wait while
`holds_unsubmitted_input` reports true.

`claude_tty` presses `Enter` once the typed text shows in the composer, and
confirms the submit when the composer is then empty (ghost text aside) or a dialog
or panel has taken its place. Otherwise the send fails. It deletes what it typed
if the composer was empty before and the text showed there; else, or if the
deletion fails, the text stays and later sends are refused until it is gone, one
repeating it with the base error. Text still in the composer once a dialog or
panel closes refuses later sends too. A backend restart forgets that text; then
only a send repeating it is refused. `claude_tty` reads the lines the agent takes
from the transcript.

The generic tmux transport presses `Enter` until the agent's confirmer reports the
message gone, a dialog opens or its attempts run out. For Codex and OpenCode it
raises `InputNotSubmittedError` with `LEFT` when a dialog opens before the first
`Enter`, and refuses later sends while that text is in the box, one repeating it
with the base error and `ALREADY_THERE`. A backend restart forgets the text. The
confirmers look for only the message's first 24 characters, so a send whose
`Enter` went in raises nothing.

## Token & context usage

Waypoint tracks two independent token measurements, both agent-owned at the
parse boundary and both backend-agnostic in the runtime and frontend.

- **Current context window** — the latest provider-reported context occupancy
  (`SessionContextUsage`, `used / window`). A plugin publishes it whenever it
  parses a fresh usage payload: structured adapters push it through the
  `on_session_update` callback; non-structured `ContextUsageSource`s call
  `runtime.update_session_fields(context_usage=...)`. The dedup signature must
  fold in the breakdown so a same-headline turn with a different composition
  still refreshes.
- **Tracked session total** — a durable, replay-safe per-turn ledger
  materialized into a `SessionTokenUsage` aggregate. A plugin builds a
  `TokenUsageRecord` from the *same* normalized categories as its snapshot,
  keyed on a **stable per-turn identity**, and publishes it via
  `runtime.publish_token_usage_record` (structured adapters receive the
  `on_token_usage` callback from `runtime.token_usage_callback()`;
  non-structured sources call the runtime directly). Storage upserts on
  `(session_id, source, record_id)`, so retransmission and tmux-artifact replay
  from byte zero are idempotent, and a provider revising a known turn replaces
  the row.

The identity is intentionally an adapter concern — Claude uses the assistant
message id, Codex the native turn id, OpenCode the upstream session + message
id. **If an artifact exposes no stable per-turn identity, do not aggregate**: a
file byte offset is a replay cursor, not a turn key (Codex's rollout), and a
working directory is not a session id (OpenCode's tmux transport). Keep the
current snapshot working and let the aggregate report `partial` coverage rather
than guessing. `display_total_tokens` is supplied only when the provider's
categories do not overlap (Claude sums; Codex uses `totalTokens`; OpenCode
omits it), so the UI never synthesizes an unsafe grand total.

The `TokenUsageRecord` also carries the **resolved model and effort in effect at
that turn**, so the usage-telemetry layer can attribute usage to the actual model
at turn time rather than the session's latest setting. That telemetry layer
([`docs/telemetry.md`](telemetry.md)) derives its facts *generically* from the
normalized event stream, token ledger, and rate-limit snapshots — the only
per-plugin obligations are populating that model/effort on the record and
implementing `rate_limit_account` (below) so provider limits attribute to an
account. A new agent gets the dashboard for free. `rate_limit_account` can be
called from any thread, so it must only read the snapshot.

### Context-window rebase (optional)

Sometimes only the *denominator* of the current context window changes, with no
fresh usage payload to trigger a republish — a model swap or a transport switch.
An agent opts into rebasing the stored snapshot in place by implementing the
`ContextUsageRebasing` protocol from
[`base.py`](../backend/src/waypoint/backends/base.py):

```python
def rebase_context_usage(self, session, *, model=None) -> SessionContextUsage | None: ...
```

Like `TerminalAppearanceResolving`, it is a `@runtime_checkable` optional
protocol rather than a `BackendCapabilities` field, and it is **dispatched on the
agent plugin** (`registry.get(session.backend)`), so one implementation covers
every transport the agent runs over and an agent that doesn't implement it simply
no-ops — no `backend == …` branch in the runtime. It is pure and data-only: it
reads the session's durable `model` (or an explicit override), recomputes only
`context_window_tokens`, and returns the rebased snapshot — `None` when there is
nothing to rebase. It must key off the durable selection, never a resolved
provider id, and clear the window (`context_window_tokens = None`) for an unknown
selection rather than fabricating a default; returning the unchanged snapshot when
the window already matches lets the runtime no-op idempotently (so an adapter that
already refreshed in-place is not double-broadcast).

The runtime invokes it after an explicit inline model change and after a transport
switch restores, under the session lifecycle lock and before the state broadcast.
This is a Claude concern: the transcript records the resolved base id, so only the
selection tells `claude-sonnet-4-6[1m]` (1M) from `claude-sonnet-4-6` (200K). Codex
and OpenCode take their window from the provider directly (Codex's `token_count`
`model_context_window`, OpenCode's per-model lookup), so they neither implement
the protocol nor need it.

## The OpenCode server API

OpenCode is driven over its 2.x server API: one `opencode serve` process per
launch target, working directory, CLI args and environment, each behind a
password Waypoint generates. A 1.x server is refused with an upgrade message.

- A Waypoint session covers its OpenCode session and that session's subagents:
  their approvals and questions appear in it, and it stays running until all of
  them finish. Their transcripts are not shown.
- Interrupt stops the subagents too. OpenCode then runs the session to take
  their results, and the session stays interrupted until new input.
- Permission modes are the permission rulesets of the session and its
  subagents, rewritten on a mode change and on restore. A subagent copies the
  session's rules when it starts. In plan mode the session runs the plan agent
  and holds that agent's own rules, so its subagents follow them from their
  first step: they can read and run commands but not edit. When a subagent's
  rules cannot be written, the session gets a note and the mode change stands.
  Leaving plan mode returns to the agent used before it.
- "Approve for session" adds allow rules to the asking session and the session
  itself; a mode change, restore or fork resets them. OpenCode's own `always`
  reply allows for the whole project and is not used.
- Model, effort (a model variant) and agent are selected on the session when
  they change. An effort the model has no variant for is refused, or dropped
  with a note when a session is launched with it.
- The tmux transport passes `--standalone`, so the TUI's tools see the session's
  environment. A custom `--server` argument conflicts with it.
- Sessions share a server, so its shells have no `WAYPOINT_SESSION_ID`. The
  CLI finds the Waypoint session from `OPENCODE_SESSION_ID`, in a subagent's
  shell too, for every command that defaults to the caller's own session.
- A local server stops with the backend, including when the backend is killed
  without a clean shutdown (Linux). A server spawn gets the same by passing
  `die_with_parent()` from `waypoint.process_lifetime` as its `preexec_fn`.

## The claude_tty composition

`claude_tty` is the clearest illustration of the (agent, transport) split: it
is the Claude agent driven over a tty-tail transport. The plugin composes
rather than inherits —

- a `ClaudeCodePlugin` instance (never `setup()`, so no structured adapter is
  built) supplies the agent knowledge: permission-mode catalogue, effort-swap
  note, the account rate-limit probe, and the conversation-file lookup. Its
  capability catalogues are referenced directly
  (`ClaudeCodePlugin.capabilities.permission_modes`, `.effort_levels`,
  `.slash_commands`) so the two backends cannot drift.
- a `TmuxPlugin` instance supplies the shared pane-wrapper transport: session
  teardown and the rate-limit refresh watcher.

The transport-specific lifecycle — tmux create/restore/fork, the
restart-with-resume control swaps, the transcript tailer, and the
AskUserQuestion dialog — lives on `claude_tty` itself.

`claude_tty` applies model, effort, and permission-mode swaps, other than an
in-place [switch back](#in-place-switch-back-optional), by relaunching the pane
with `claude --resume <thread>` plus the selected `--model`, `--effort`, and
`--permission-mode` flags. A swap on a running session interrupts the live turn
before resuming, so the plugin sets `settings_change_interrupts_turn` and the
composer warns first. A resume with no `--model` restores the conversation's own
model, so picking the default relaunches with `--model default`, and later
relaunches keep it until a reply records the running model as the chosen one.
That is deliberately different from `claude_code`, which sends model and
permission changes over Claude's stdio control protocol mid-turn and uses
restart-with-resume only for effort changes. Thread discovery/import reads the
same `~/.claude/projects` transcript store as `claude_code`, so the same
Claude threads appear under both backend ids.

`claude_tty` reads permission dialogs off the pane and names the call each asks
about when that is certain ([call
verification](pending_asks.md#call-verification)):

- The candidates are the pending calls of the main transcript, or of the named
  subagent's, together with the requests the [permission
  hook](#the-permission-hook) filed. A record and a request of one call count
  once. A dialog names a call when those consistent with everything it draws are
  a single call, or identical calls of one transcript, of which the oldest is
  named. The ask then has that call's whole input.
- A tool approval is verified only when the hook filed the call it names. A
  transcript record alone names a call without verifying it.
- With two requests of one tool waiting, neither is confirmed until one is left:
  the same request twice counts once. The count is over the filed requests of
  the main thread, or of the subagents the dialog's heading can name, whatever
  they ask. A "Tool use" heading (a web search, a subagent launch, an MCP tool)
  does not say the tool, so any filed request counts for it. The dialog still
  names the call that fits it.
- A tool approval also carries, as `dialog_notes`, what the dialog says besides
  the call: the lines the call is not compared with, such as why Claude asks or
  that a path resolves through a symlink. An MCP server's description of the
  tool called, a Skill's own description between the dialog's rules, and the
  footer, its "One-time Yes only: …" included, are not notes.
- Claude blocks some requests by itself after two minutes and counts down above
  the question. The time is no part of the request: the card, the notification
  and a reply stay good while it runs, and the note says what Claude will do
  without the time.
- Commands, diffs and new files are compared line by line. A run of whitespace
  within a line reads as one space, so its length is not compared, nor is a run
  at a line's end or a command line's indentation. Words are joined across
  wrapped rows without a space only where the upper row is filled to the
  dialog's edge. Other tools' arguments are compared more loosely: a line break
  reads as a space, and a wrap may or may not stand for one.
- Claude draws the `Bash command (unsandboxed)` heading only while sandboxing is
  on. It matches a call with `dangerouslyDisableSandbox`, and the plain heading
  one without.
- A plan approval is verified when its text is the content of the plan file the
  dialog names and the hook filed its ExitPlanMode call: the newest for that
  file, where every filed ExitPlanMode request waiting asks the same besides the
  plan's text. The card carries
  the call's whole input, such as the `allowedPrompts` the dialog does not draw.
  A footer too long for the pane cuts the path short, which the call completes.
  Without a call the card has the file's text only where the path is drawn
  whole, and with an unreadable file it has no text. Claude's "Exit plan mode?"
  dialog, raised when plan mode is left without a plan file, is a plan approval
  without text, verified by its filed ExitPlanMode call; approving it returns to
  `default`.
- A named `Edit`, `MultiEdit` or `Write` carries the diff of the change to
  the file as it is on the session's host, and none when the file cannot be read
  whole as text. When the file changes while the card is open, the card is
  raised again, and a reply to the old one is refused.
- Some dialogs cannot be compared whole and stay unverified: on a pane too
  narrow for the heading; a request taller than the pane, whose heading scrolls
  away (on the 120x50 pane of a session, a new file of more than 37 lines, or an
  edit replacing one line with more than 34); a `Write` of text with CRLF line
  endings, or to a relative path; an `Edit` with an empty `old_string`; and a
  path so long that Claude draws part of it as `[+N chars]`.
- A call Waypoint saw answered, by a reply or by an input box that stayed empty,
  is not named again, nor is one known only from its record once another dialog follows its
  own. After a request answered while no call was named, the first look that
  finds records reading like it and made before the answer, by their timestamps,
  excludes them, and the request is then forgotten.

Approving presses the digit of the Yes option and declining presses Esc, only
while the pane still shows the request. Messages are typed only while the
composer is drawn.

When Claude's safeguards flag a message, Claude Code either switches models by
itself or opens a dialog: a "Model switch" popup the first time, and "Session
paused" once switching is off.

- A dialog is recognised by its title, its two choices and its footer. It is
  raised as an `AskUserQuestion` card carrying the dialog's own text and choices,
  marked `optionsOnly`; the popup's free-text row is not offered. The card is
  `ACTIONABLE` only while the pane shows that dialog. An answer presses the
  option's digit and a cancel presses Esc, only while the pane still shows it.
  An answer is refused while the popup's free-text row is highlighted.
  A dialog answered in the terminal closes its card, and a restarted backend
  adopts the open card.
- An answer that ends the turn (staying, editing the prompt, or cancelling)
  leaves the session idle.
- On staying or editing, Claude puts the message back in its input box. Waypoint
  quotes it in a note, returns it as `returned_input` to the client that
  answered, and clears it before the next send while the box holds exactly that
  text.

A switch, reported by a `model_refusal_fallback` record, leaves the session's
`model` as the chosen one, records the running one in `fallback_model`, and adds
one note. A reply from another model, or a model change or relaunch through
Waypoint, clears it. A `/model` pick in the terminal clears it too, and becomes
the chosen model.

A session with no chosen model takes the one Claude switched from as its chosen
model. Setting the chosen model again switches back. Relaunch, reconnect and
fork pass the chosen model. `claude_code`'s structured transport records a
switch the same way and changes the model in place.

`claude_tty` switches back without restarting, so background tasks keep running:
it types `/model`, moves to the chosen model's row and presses `s`, which sets
the model for the session only and writes no setting. The session's `model` is
unchanged. Where it cannot (a turn is running, the terminal holds a dialog or
text, the selector lacks the model, or the pick fails), a switch back restarts
the session.

- It types only between turns, into an empty input box with no dialog up, and
  checks the screen before each key. A message sent meanwhile waits.
- The row is matched on Claude's own name for the model, or on its id in a
  "Custom model" row. The "Default" row is never picked.
- A pick that fails closes what it opened. A backend restarted during a pick
  closes it, or records the switch where Claude had made it.
- The selector lists the aliases' models, and another one only while it runs.

With `plugin_configs.claude_tty.auto_switch_back` on, a `claude_tty` session also
switches back by itself. Claude is launched with `switchModelsOnFlag`, so it
switches without asking, and a chosen version, such as `claude-sonnet-5-5`, is
named with `ANTHROPIC_CUSTOM_MODEL_OPTION` so that the selector lists it. A
session already running when the setting is turned on is launched with both at
its next restart, and one with its own `--settings` keeps those instead.
Waypoint switches back once the session is idle: 30 minutes after the first
switch, then 1 and 2 hours. A session already on the other model when the setting
is turned on is switched back once it is idle, without the wait. A compaction
restarts the count, and a session still on the other model is then switched back
at once. From the fourth switch or failed try since a compaction, it waits for
the next one. It never restarts a session.

`/clear` starts a new conversation in a new transcript, whose `derived-from`
header record names the old thread with `via: "clear"`. After a `/clear` sent
through Waypoint, the transport looks for that transcript for a few seconds and
moves the session's `thread_id` and tailer onto it. A `/clear` typed into the
attached pane, or still queued behind a turn when the lookup ends, is not
followed.

Claude copies a conversation into a new transcript when a resume meets another
account (its "This session belongs to another account" dialog offers the copy)
and when `/branch` runs in the pane, and the process then writes only the copy.
Waypoint launches Claude with `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`, the Claude
agent's `default_env`, on every launch path, SSH targets included, so a resume
under another credential continues the same transcript. A session's launch env
sets it to `0` to show the dialog.

A process that moves onto a copy, from the dialog or a terminal `/branch`, takes
the session's `thread_id` and tailer with it; the session records a note and
closes its open questions.

- A copy is a transcript whose own `derived-from` records, those written under
  its own id, end with the thread it came from and record a `branch` edge to it.
  The `compact` edge the CLI adds from a transcript to itself is ignored, so a
  copy that has compacted is still one. A fork records `fork` alone, a `/clear`
  successor `clear`, and a Waypoint fork's records carry the
  source's id, so none of them is a copy. A thread another Waypoint session runs
  on is never followed. The lineage is read from the last MiB of the transcript;
  when that holds copied records and no lineage, the copy has written none yet;
  when it holds neither, the first record the copy wrote is searched for from the
  start of the file, through the copied prefix.
- A local session's tailer checks the process's registry entry,
  `<config dir>/sessions/<pid>.json`, which must name the session's tmux pane.
  When it names a thread that the lineage shows to be a copy of the session's
  thread, directly or through other copies, the session moves onto it as after
  `/clear`. The new tailer starts at the copy's own records, after those of the
  copies passed through.
- A restore moves the session onto the copy its conversation continued in, one
  made outside Waypoint included. A boot restore of a local pane, and a model,
  effort or permission swap of a local session, ask the process's registry entry,
  the swap before the pane is killed. An exited reattach and a remote session
  look in the thread's project folder for copies written after it, and for
  copies of those, and take the most recently written thread, the session's own
  included. That search finds a copy by the `forkedFrom` tags in the first 64 KiB
  of its transcript, read up to 1 MiB while it shows neither a tag nor a
  conversation record. The copy is resumed when the CLI can find it, otherwise
  its parent.
- Copies are followed live for local sessions. A remote launch target finds its
  copies at restore and relaunch. Thread import, forks, side questions, the
  structured transport and the generic `tmux` transport keep the thread the
  session records, as does a `/resume` onto an unrelated thread. An exited
  session switched to an account profile finds its copy when the profile shares
  the transcript store. A backend restart while a copy's own records are unread
  resumes at the copy's end, so those records do not appear in the session.

Claude moves a session's transcript into another project folder when the
session changes its working folder (`EnterWorktree`, `ExitWorktree`, `/cd`) and
writes a `relocated` record. The transport finds the moved transcript by thread
id, and the session's `cwd`, repo name and branch follow the recorded folder, so
relaunches, forks and side questions start there, or in the folder the session
was created in if that one has been removed. An SSH session keeps its repo name,
and its branch is cleared on a move. The assistant session keeps its workspace folder.

`AskUserQuestion` needs special handling because the TUI withholds the
tool_use record from the transcript until the popup is resolved, so the
question is invisible to the tailer while it blocks the turn. The dialog
poller detects the question screen and sends `Esc`, which makes the TUI flush
the full structured `questions` record (and a "user rejected" result) to the
JSONL. The normalizer, armed by the poller, surfaces that record as a
`WAITING_INPUT` `AskUserQuestion` tool_call — the same card the frontend
renders for `claude_code` — and swallows the rejection so the card stays
answerable. `answer_question` then delivers the answer as an ordinary user
turn (the pane is back at the ready prompt), the way `claude_code` carries it
on a denied tool, and emits a synthetic tool_result so the card resolves to
answered. Cancelling that card sends nothing to the pane and marks the session
idle when nothing else waits on the human.

### The permission hook

A `claude_tty` launch loads a plugin named `waypoint-approvals` with
`--plugin-dir`, which holds a `PermissionRequest` command hook. Claude lists it
under `/plugin` and `/hooks`. The hook files each request's JSON and prints
nothing, so it neither decides nor changes the dialog. Claude runs it beside the
person's own hooks, and their settings files and `--settings` stay as they are.
A launch adds it for Claude Code 2.1.0 or newer. An older CLI, an SSH host whose
`claude --version` cannot be read, and a hook that cannot be written leave the
session without it, and `disableAllHooks` or a managed-only hook policy silences
it. Claude reads the hook at startup, and again on `/reload-plugins`.

The plugin and the requests sit in
`<data dir>/sessions/<session>/.waypoint-private/claude-hook/`, or in
`~/.waypoint/.waypoint-private/claude-hook/<session>/` on an SSH session's host,
readable by the user alone. A request can hold a command or a file's content.
The workspace explorer never serves `.waypoint-private`. A launch keeps at most
16 requests of 2 MiB each. Waypoint removes a request once it replies to it,
once the input box has stayed empty for about 5 seconds after it, or when the
pane stops. The box counts only while it is the session's own and nothing over
it is a request, drawn there or still on its way: a message being typed or just
cleared, and the agents view (`←`), prove nothing. Nor does the box answer a
request while the transcript of the thread that asked shows a call of its tool,
made by then, without a result, or cannot be read; a subagent's, which can
record a call late, also has to show another message or an interrupt since. A
background subagent's dialog is drawn only once every permission hook has
finished, so its request can wait with nothing on screen, and it lives on
through `/clear`, so its request is checked against the conversation it names.
Another dialog following a request removes nothing. One answered at the
terminal, by a person's own hook or while no call was named can so stay until
the box has next been empty for those seconds, longer while its call runs, and
until the launch ends where its subagent was stopped, and while it stays no
other request of its tool is confirmed. A main-thread request whose call is not
recorded yet can be taken as answered by another conversation's input box, and
stays unverified. While a subagent's request from before a `/clear` waits and
that subagent has written nothing since, no subagent's request is verified. The
folder is removed when the session is terminated or deleted. A request that
cannot be read whole is left out together with the rest, until the launch ends,
and the transcript stands alone, as it does while the folder holds 16, since an
older one may be gone. A `PreToolUse` hook that rewrites a call leaves the
transcript and the request disagreeing, so a dialog that both fit stays
unverified.

## The event envelope

Every persisted event carries `metadata.version: 1` (stamped in
`storage.append_event`). The canonical schema is `EventEnvelope` in
[`backends/events.py`](../backend/src/waypoint/backends/events.py),
with these fields:

```python
class EventEnvelope(BaseModel):
    kind: EventKind
    text: str
    status: SessionStatus | None
    item: ItemPayload | None       # tool_call/tool_result/agent_output
    approval: ApprovalPayload | None
    metadata_version: Literal[1]
    extra: dict[str, Any]          # backend-private overflow
```

Per-plugin `normalize.py` modules turn raw protocol events into the envelope
shape. The frontend's `parseEvent` (`packages/web-core/src/events.ts`) reads
the envelope back out into typed fields, so renderers don't each re-derive
them from `metadata`. When an agent bumps its protocol, the change lands
inside that agent's `normalize.py`; the frontend reader stays put.

### Status

An event's `status` becomes the session's status, and `None` keeps the current
one. Set it only for a turn boundary (a turn starting, ending, or waiting on the
human) or the turn's own activity. Any other record (bookkeeping, background task
progress, compaction results, queued or transcript-only messages) carries `None`,
since it can arrive while the session is idle.

Codex reports a turn's whole diff again each time it grows. The adapter stores
one `Turn changes: +N -M` note as the turn ends, from the last report, with a
size-capped preview of the diff and no status.

### Deferred results

A `tool_result` with `metadata.result_deferred: true` only acknowledges that the
call was launched. A plugin sets the flag from the agent's own structured record
of the result, never from its text, and only where it also records the task
notification that brings the outcome.

A result that started a background task also carries its id as
`metadata.background_task_id`, set the same way: a background command, a
command the CLI moved to the background after its timeout, a monitor and an
async subagent. A successful call that stopped a task carries the id it stopped
as `metadata.stopped_task_id`, since no notification follows. The v2 frontend
lists a task from its launching result and ends it on a notification that names
it or on its stop. Only Claude sets both keys
(`task_result_metadata` in `claude_code/normalize.py`, for the structured
adapter, the `claude_tty` transcript and the history import), so a session of
any other agent lists no background tasks.

The v2 frontend gives a call the latest task notification whose `tool_use_id` is
the call's `item_id`. A later notification that names only the same `task_id`
belongs to the last call that named that task, by its launch result's
`background_task_id` or a notification's `task_id`. The notification stands in for
the call's result when its `kind` is `agent`, when the result is deferred, and
for any subagent call: its report preview is the call's result, with the
report's attachments where the preview is cut, and a `status` other than
`completed` marks the call failed. An `agent` report reads as prose, any other
as output. A deferred call with no notification shows as running.

### Call summaries

`metadata["summary"]` is a one-line description of a tool call, on the call's
`tool_call` event and on the `approval_request` that asks about it
(`SUMMARY_METADATA_KEY` and `set_summary` in
[`backends/events.py`](../backend/src/waypoint/backends/events.py)). Backticks
mark its machine strings. It is the agent's own description of the call, or
Codex's parse of a command; apart from that parse, a normalizer never composes
one from a tool's title, path or command. A call without one has no key.

| Agent | Source |
| --- | --- |
| Claude (both transports and history import) | The `description` input of `Bash`, `Agent`, `Task`, `Monitor` and `PowerShell`. On any other tool that key is an argument of the call. |
| OpenCode | The `description` input of the `subagent` tool. `shell` has none. |
| Codex | One read, search or listing from `commandActions`, such as ``Read `SKILL.md` ``. Calls only. |

A Codex call has a summary only when that one action is the whole command line,
its output piped at most into `head`, `tail`, `wc` or `nl` given flags and
numbers
([`codex/command_line.py`](../backend/src/waypoint/backends/codex/command_line.py)):
Codex leaves other commands of a line out of `commandActions`. A Codex approval
has none, because Codex types a command by its program's name, so a parsed read
can run other programs (`awk`, `rg --pre`).

A transport that reads dialogs off a screen sets it only for a call it matched.
Clients treat it as untrusted agent text: it titles an approval only where
[`session/wholeRequest`](../packages/web-core/src/session/wholeRequest.ts) finds
no hidden or direction-changing characters in the request, nothing asked beyond
the call and no `dialog_notes`, and, away from its session, the call verified. A list or card judges only what the
[pending ask](pending_asks.md#bounded-payloads) carries: `summary` and
`tool_input` with their long strings cut, and no `request`. A backend whose
request can ask for more anywhere but the `tool_input` keys
`session/wholeRequest` knows gives that approval no summary.

### Capture seams

A normalizer can hand the runtime a file, a blob of text or a picture by tagging
an adapter event with a transient metadata key. `_emit_adapter_event` pops each
one, runs its sink, and never persists the key itself.

| key | value | result |
| --- | --- | --- |
| `capture_host_files` | host paths | pinned attachments on `metadata.attachments` |
| `capture_host_text` | host paths | content within `inline_capture_max_bytes` on `metadata.captured_text`; anything larger, binary, or unreadable becomes an attachment |
| `capture_inline_blobs` | `{filename, text, mime}` or `{filename, base64, mime}` entries | pinned attachments, with their ids listed on `metadata.inline_attachment_ids` so a consumer can tell them from a separately captured report |
| `capture_pictures` | [`InlinePicture`](../backend/src/waypoint/backends/pictures.py) entries a tool result held | [tool pictures](#tool-result-pictures-optional) on `metadata.attachments` |
| `capture_host_pictures` | paths of pictures a tool opened | tool pictures, for files that read as a picture; a session on an SSH target is skipped |

Another transient key, `capture_origin`, tags every file attachment the sinks
create on that event with an `AttachmentOrigin` (`task_output` for
task-notification reports); the session Files panel shows it as a label.

Each sink is best-effort and never raises into the emit path: a missing,
oversized, or unreadable entry is skipped. The seams are backend-neutral —
they read no plugin id and no per-agent schema.

The sinks also run on events an agent's history converter returns to
`seed_thread_history`, so an imported event can carry the same keys.

### Sent files

The apps draw a `tool_call` event as sent files when its `tool_name` is
`SendUserFile`: `metadata.payload.input` holds `files` and an optional
`caption`, and `metadata.attachments` holds the files, pinned so the orphan
sweep keeps them.

Claude Code's `SendUserFile` call makes one through `capture_host_files`. Any
agent makes one with `waypoint sessions post-files FILE... [--caption TEXT]`,
run in its session's shell. `POST /api/sessions/{id}/posted-files` stores one
event per post: at most 20 files, each within `max_upload_bytes`, and a caption
of at most 2000 characters. A refused post stores nothing. The event's
`metadata.method` is `waypoint.posted_files`: it carries no status and is not
counted as a tool call. A terminal-only session has no chat, so its posted
files show in the Files panel.

Before storing the event, the runtime waits up to 2 s for the transport's
`settle_transcript(session)`, in which a transport that tails a transcript
(`claude_tty`) stores what the agent has recorded, so the shell call precedes
the files. The event is stored either way.

### Opening a served file

The attachment and workspace raw routes take the token in the address. Only a
raster image, audio, video or a PDF is served at that address, as a browser can
send the address of anything it renders as markup on to another server. A request
for any other file with the token is redirected to an address that holds a key
for that one file instead, so a client that fetches a file follows redirects. A
key opens its own file for up to 24 hours and grants nothing else; reopen the
file from Waypoint for a new one. The server's log shows neither the token nor a
key.

Every type but `application/pdf` carries `Content-Security-Policy: sandbox`, and
only an HTML or XHTML file runs scripts. Audio and video add `allow-same-origin`,
which a browser's player needs to load them. Every served file carries
`Referrer-Policy: no-referrer`. An HTML or XHTML file is served
`sandbox allow-scripts` (with forms, dialogs, new tabs and downloads) in an
origin of its own. The page cannot call the API, and `localStorage` and cookies
are not available to it.

### Visibility

The transcript's Important view keeps every user, agent, tool, and approval
event, and a system note only when one of its text rules matches. A plugin
overrides that per note with `metadata.visibility`, built with `mark_detail` /
`mark_important` from `backends/events.py`:

| value | effect |
| --- | --- |
| `detail` | hidden from Important, shown under All events; for lifecycle notes such as turn started/completed |
| `important` | shown in Important whatever its text; for warnings and notices the human should see |

Errors, interruptions, and approvals stay important without a marker. The
frontend reads only the key, never the backend id.

### Streamed items (optional)

An agent whose transcript items arrive as many events implements `StreamedItems`
from [`base.py`](../backend/src/waypoint/backends/base.py) on its agent plugin:

```python
def stream_mark(self, metadata: Mapping[str, Any]) -> StreamMark: ...
```

It is pure and reads live and stored events alike. Its `StreamMark` marks pieces,
item completion, and the start and end of turns. The agent also calls
`runtime.item_streams.finish(session_id, item_id)` when an item finishes,
including one whose completion emits no event. An event belongs to the item its
`metadata.item_id` names, and an item's events of one kind (`agent_output`,
`tool_result`) merge only if one of them is a piece. Codex implements it.

Sockets carry every piece as it streams. Once the item has finished, its turn
has ended, or its session has exited, storage holds one event per item and kind,
merged by the clients' own rules, with:

- the last event's `id`, so a `cursor` catch-up returns it;
- the first event's `sequence`, so it keeps its place in the transcript and an
  older page returns it to a client holding only the item's end;
- `metadata.whole_item_through`, the last sequence it holds. A client replaces
  what it holds of the item with it and drops later deliveries up to that
  sequence.

A session never reuses a sequence a merge or a clean-up freed.

An item must not continue across a server restart, or across a session's exit
and resume. The server merges an item it saw begin, and leaves one whose events
were stored just before its first observed event as pieces.
`waypoint maintenance merge-streamed-events` merges those, and every item the
server never saw finish, such as one cut off by a crash.

### Tool result pictures (optional)

The pictures a tool result holds reach a client as attachments of its event,
never as bytes inside it. An agent whose results hold them in `metadata`
implements `ResultPictures` from
[`base.py`](../backend/src/waypoint/backends/base.py) on its agent plugin:

```python
def split_result_pictures(
    self, text: str, metadata: Mapping[str, Any]
) -> PictureSplit | None: ...
```

It returns the event without its pictures, and the pictures in order. One that
stood among content blocks leaves a text block there naming its kind (marked
`waypoint_picture`). It decodes nothing and leaves its input as it is. The
runtime applies it to events whose metadata has a `payload`: new ones, imported
history, and stored ones as `GET /events` serves them, so it must read every
shape the agent has stored. A `tool_call` event that repeats its result's
pictures loses them and gains no attachments. Call arguments are not split. The
v2 transcript leaves a marked block out of the call's output where it is in
`payload.content`, or in a Codex item's `result.content`, `output` or
`contentItems`.

A normalizer that has a picture in hand and keeps none of it in `metadata` tags
the event with `capture_pictures` instead. Claude Code (also for sessions on the
`claude_tty` agent id) and Codex implement the protocol. OpenCode tags its
events, and implements the protocol for the tool parts OpenCode 1 stored. A file
the agent only opens, such as Codex's viewed image, is read while the event is
live, with `capture_host_pictures`.

A tool picture is an attachment of its event with origin `tool_result`. It lives
apart from the session's files: the Files panel and "delete all attachments"
leave it alone, the orphan sweep never takes it, a fork copies it, and deleting
the session removes it. Its id is a digest of its content. One over
`max_upload_bytes`, one that is not valid base64, or one that cannot be written
is taken out of the event and not stored.

For any agent with `ResultPictures`, `waypoint maintenance clean-history` rewrites
a stored tool result that still holds its pictures to the event a client is
served. A row stays as it is if a picture of it cannot be stored, if it is a call
holding a picture no result of its session keeps, or if its turn may still run.

`AttachmentSpec` carries `width` and `height`, as displayed, for a PNG, JPEG,
GIF, WebP or BMP picture. Both come from the file's header, so a picture cut
short after its header still has them (a truncated WebP does not). A picture of
more than 50 million pixels is never opened. A PNG, such as a long screenshot,
has the size its header claims; another format has none, and a file of one that
an agent only opens is not attached. Width and height are also null for any
other file and an unreadable one. A stored event that lists a picture without
them is served with those its header gives.
`GET /api/sessions/{id}/attachments/{aid}/thumbnail?size=256|640|1280&token=…`
serves a WebP of the picture's first frame: the part whose width over height
lies within 0.42 and 5, cut from the top left, its longest side at most `size`
and never enlarged. It is written on first use and cached. A 404 means there is
none to give (another format such as SVG, an unreadable file, 16-bit greyscale,
or over 50 million pixels), and the original then stands in.

### Superseded turn notes (optional)

An agent that reports a turn's state anew at each change to it, such as the
turn's diff, stores only the last report. History stored with every report is
cleaned by `waypoint maintenance clean-history`, for an agent that implements
`SupersededTurnNotes` from
[`base.py`](../backend/src/waypoint/backends/base.py) on its agent plugin. It
extends `StreamedItems`, whose `stream_mark` says where turns start and end:

```python
superseded_note_name: str  # what the command calls these notes

def turn_note(self, metadata: Mapping[str, Any]) -> TurnNote | None: ...

def slim_note(self, metadata: Mapping[str, Any]) -> SlimmedNote | None: ...
```

`turn_note` reads the state of a turn's note that an event stores: its `turn`,
and `superseded_by(later)`, whether a later state holds all of it. `slim_note`
returns a note as it is stored today, or `None` where it already is so;
`holds_more` is set where the note keeps content its preview shows only part of.
All are pure, and read stored events. Of a turn that is over (one that completed,
that a later turn followed, or whose session exited) the command deletes the
notes a later one supersedes and slims the rest.

Codex implements it for its turn diff notes. A note is superseded where a later
one shows every file it shows, each from the same starting blob (the `index` line
of the diff). Codex up to 0.170 begins a new diff for a turn reopened under the
same id, and the last note of the earlier diff stays.

## Frontend catalog

`/api/backends` returns every registered plugin's id, label, badges, and
capability descriptor. `/api/me.backends` carries the same payload so the
bootstrap can hydrate the picker without a second round-trip.

The frontend consumes it via:

- `packages/web-core/src/backends.ts::useBackendCatalog()` — React hook fed by
  `MeResponse.backends`, falls back to `/api/backends` when rendering before
  login.
- `humaniseBackend(id)`, `transportLabel(transport)`, `fidelityFor(transport)`,
  `supportsResume(transport)`, `supportsStructuredApproval(transport)`,
  `supportsShellCommands(transport)`,
  `permissionModesFor(backend)`, `permissionModeLabel(backend, value)` — all
  accept an optional `BackendCatalog` and fall back to a hand-mirrored map of
  the built-ins so pre-bootstrap callers still render sensibly.

`Backend` and `SessionTransport` are plain `string` aliases, not closed
unions. Adding a backend doesn't require a TypeScript edit.

## Adding a new agent

Worked example: shipping a hypothetical OpenCode agent with its own
structured transport.

### 1. Create the package

```
backend/src/waypoint/backends/opencode/
├── __init__.py            # re-exports OpenCodePlugin
├── plugin.py              # the BackendPlugin + AgentLaunchContract impl
├── adapter.py             # protocol driver (process / WS / SDK client)
├── transport.py           # TransportAdapter impl
├── normalize.py           # raw event → EventEnvelope
└── permission_modes.py    # if applicable
```

Look at `backends/codex/` for a model with a structured streaming adapter and
live model discovery, or `backends/tmux/` for a heuristic-only fallback that
opts out of every inline knob.

### 2. Implement the contracts

Each method has a default in either Claude's or Codex's plugin to crib from.
Mix in `DefaultLaunchContract` and override only the `AgentLaunchContract`
methods your CLI supports. The smallest viable plugin (no model/thread/
permission support, acts like the tmux fallback) only needs:

- `id`, `transport_id`, `label`, `capabilities` (with the relevant
  `supports_*` flags `False`)
- `transport_view`
- `restore_session` (idempotent reconnect)
- `create_session` (the one method that must do real work)
- `setup` / `shutdown` / `register_routes` defaulting to no-ops
- `apply_permission_mode` / `apply_model` / `apply_effort` raising
  `HTTPException(400)` to match the disabled flags
- `effort_swap_message`, `validate_permission_mode`, `list_models`,
  `list_threads`, `import_thread`, `answer_question`, `approve_plan`,
  `maybe_handle_input`, `post_approval` — all no-op / raise-as-appropriate
- the `AgentLaunchContract` methods left at their `DefaultLaunchContract`
  defaults unless the agent is also driven by a generic transport (see below)

### 3. Register it

For built-in plugins (those that ship inside the waypoint package), edit
[`backends/bootstrap.py::build_default_registry`](../backend/src/waypoint/backends/bootstrap.py):

```python
def build_default_registry() -> BackendRegistry:
    registry = BackendRegistry()
    registry.register(ClaudeCodePlugin())
    registry.register(ClaudeTtyPlugin())
    registry.register(CodexPlugin())
    registry.register(OpenCodePlugin())
    registry.register(TmuxPlugin())
    _register_entry_point_plugins(registry)
    return registry
```

For **third-party** plugins shipped as a separate Python package, publish a
`waypoint.backends` entry point in your `pyproject.toml` instead of editing
waypoint:

```toml
[project.entry-points."waypoint.backends"]
opencode = "waypoint_opencode:build_plugin"
```

The value resolves to either a callable that returns a `BackendPlugin`
instance or a plugin instance directly. Discovery runs once at registry build
(process startup); failures during `load()` are logged and skipped so a broken
external plugin can't take the runtime down.

Either path: the runtime's session lifecycle, API endpoints, scheduler
validation, and frontend picker all pick the plugin up at the next process
restart.

### 4. (Optional) Add launch-target plumbing

If your agent needs SSH-launched sessions, three pieces are involved:

1. [`launch_targets.py`](../backend/src/waypoint/launch_targets.py) stays
   plugin-agnostic — it owns `SshLaunchTargetConfig` and a single
   `plugin_configs: dict[plugin_id, PluginLaunchTargetConfig]` mapping
   dispatched at validation time to each plugin's `launch_target_schema`.
   Presence of a key means "this target supports the plugin"; omitting
   `plugin_configs` entirely defaults to every registered non-fallback plugin.
2. Each plugin declares its own
   `launch_target_schema: type[PluginLaunchTargetConfig]`. Plugins with no
   per-target knobs beyond `remote_bin` (Claude, tmux) point at the base
   class; Codex extends it with `config_overrides` for the `--config K=V`
   flag. The validator parses each per-target block against the matching
   plugin's schema and exposes typed instances via
   `target.plugin_config(plugin_id)`.
3. Backend-specific remote-launch builders live next to the plugin in
   `backends/<id>/remote.py` — see
   [`backends/codex/remote.py`](../backend/src/waypoint/backends/codex/remote.py)
   and
   [`backends/claude_code/remote.py`](../backend/src/waypoint/backends/claude_code/remote.py).
   The plugin's `remote_executable(launch_target)` reads
   `launch_target.remote_bin_for(self.id, self.capabilities.cli_binary)`.

### Password-based SSH targets

By default an SSH target authenticates with whatever the local `ssh` binary
discovers (keys / agent). A target can instead opt into UI-prompted password
auth with `ssh_auth: password`. Because the agent protocol streams over a
non-interactive `ssh` subprocess, the password is never handed to those calls;
instead it seeds a single multiplexed **ControlMaster** connection once, and
every later call (the agent launch, the Codex SDK's own `ssh`, OpenCode's serve
tunnel, all background probes) reuses that authenticated socket with no
password — they already splice `*target.ssh_args`, which carry the shared
`ControlPath`.

- A `password` target **must** configure `ControlMaster`/`ControlPath`/
  `ControlPersist` in `ssh_args`; config load fails loudly otherwise.
- The host needs **OpenSSH >= 8.4** (for `SSH_ASKPASS_REQUIRE=force`). The
  password is fed to the one-time master seed via the committed, secret-free
  [`ssh_askpass.py`](../backend/src/waypoint/ssh_askpass.py) helper and is never
  stored, logged, or persisted to a session record.
- Flow: the frontend prompts when a `password` target is selected (or on a `409
  ssh-master-required` from a request that needs the host),
  `POST /api/launch-targets/{id}/connect` seeds the master via
  [`SshMasterManager`](../backend/src/waypoint/ssh_master.py), and the request is
  sent again. `GET .../status` reports liveness; `POST .../disconnect` closes the
  socket.
- **Drop / reconnect:** when the master dies (`ControlPersist` timeout, network
  drop, backend `stop()`), its multiplexed sessions drop and background probes
  go stale rather than hang (`ssh_capture` is bounded by `ConnectTimeout`).
  Boot restore skips `password` targets with no live master. The user
  reconnects (re-entering the password) and uses `/reattach` to revive sessions.

## Adding a new transport

A transport is "how an agent is driven". There are two shapes.

**A native transport for one agent** is just a `TransportAdapter`
implementation returned from that agent's `transport_view`. It owns
`send_input` / `interrupt` / `terminate` / `respond_to_approval` /
`terminal_snapshot` against whatever channel the agent speaks (a subprocess
stream, a websocket, an SDK client). No registry change is needed — it ships
inside the agent package (`backends/<id>/transport.py`). A channel that can show
a dialog capturing input overrides `input_blocked`; agent and scheduled messages
are held while it reports true. One that can tell a message was typed and not
submitted follows [Submit confirmation](#submit-confirmation).

**A transport registered as its own plugin** — the generic `tmux` pane wrapper
that drives any agent, or an agent-bound tail like `claude_tty` for the Claude
agent — has a distinct `transport_id`. It does not duplicate agent knowledge:

1. Subclass or compose the shared `TmuxTransport` (input injection,
   pipe-pane logging) for the channel mechanics.
2. For everything agent-specific at launch time — model/effort/permission
   flags, the pregenerated or post-launch thread id, the resume form, and the
   conversation-file check — call the agent through the `AgentLaunchContract`
   rather than branching on the agent id. The `tmux` plugin resolves the agent
   with `registry.get(session.backend)` and dispatches the contract; that is
   why it carries no agent literals.
3. For a transport bound to a *specific* agent (the `claude_tty` shape),
   compose that agent's plugin instance for its catalogues and probes — do not
   re-import its internals — and compose a `TmuxPlugin` instance for the shared
   pane-wrapper infrastructure. Register the composed plugin in
   `build_default_registry`.

If a generic transport should be the managed-launch fallback (used when a
structured agent's adapter isn't ready), set
`is_fallback_for_managed_launch=True` on exactly one registered plugin — today
that is `tmux`.

### Test it

A minimum smoke pass:

```bash
cd backend && uv run pytest -q
cd backend && uv run mypy src
cd backend && uv run ruff check src tests
cd frontend && npx tsc --noEmit
cd frontend && npm run lint
```

Then a manual flow:

1. `waypointctl restart`
2. Open the frontend; the new backend appears in the picker on the launch
   panel and the `humaniseBackend` fallback renders its label.
3. Launch a session. Verify events arrive with `metadata.version=1` and your
   `EventKind`s land on the right transcript card.

## Bumping an existing backend

When Claude or Codex ships a new protocol message:

1. Codex: give each new item type or notification method an entry in
   `backends/codex/event_registry.py` — a renderer, or `Ignored(reason)`.
   `test_codex_event_registry.py` fails after an SDK bump until every name in
   the SDK's `ThreadItem` union and notification registry has one. Claude: add
   a branch to the `format_*` helpers in `backends/claude_code/normalize.py`.
2. If the change introduces a new control knob, extend `BackendCapabilities`
   (and place the field on the matching axis — `AgentCapabilities` or
   `TransportCapabilities` — so the split stays a total cover) and the matching
   `apply_*` method on the plugin. The frontend's `useBackendCatalog` and
   `BackendDescriptor` types pick it up via the next `/api/backends` payload.
   The capability golden test pins that payload, so regenerate its fixture
   deliberately when the contract intentionally changes.
3. Update `README.md`'s "Supported agent versions" table to reflect the new
   tested release.

## File-pointer reference

- [`backend/src/waypoint/backends/base.py`](../backend/src/waypoint/backends/base.py)
  — the `BackendPlugin` Protocol, the `AgentLaunchContract` Protocol, and the
  `DefaultLaunchContract` mixin.
- [`backend/src/waypoint/backends/capabilities.py`](../backend/src/waypoint/backends/capabilities.py)
  — `BackendCapabilities` (flat compat aggregate), `AgentCapabilities`,
  `TransportCapabilities`, `PermissionModeSpec`, `SlashCommandSpec`,
  `ModelSource`.
- [`backend/src/waypoint/backends/events.py`](../backend/src/waypoint/backends/events.py)
  — `EventEnvelope` schema.
- [`backend/src/waypoint/item_streams.py`](../backend/src/waypoint/item_streams.py)
  — merging a finished item's streamed events, live and in stored history.
- [`backend/src/waypoint/backends/registry.py`](../backend/src/waypoint/backends/registry.py)
  — `BackendRegistry` and `get_registry()`.
- [`backend/src/waypoint/backends/bootstrap.py`](../backend/src/waypoint/backends/bootstrap.py)
  — `build_default_registry()` is the registration entry point.
- [`backend/src/waypoint/backends/claude_code/plugin.py`](../backend/src/waypoint/backends/claude_code/plugin.py)
  — full reference agent (static models, stdio control-protocol approval,
  support bundle, launch contract).
- [`backend/src/waypoint/backends/claude_tty/plugin.py`](../backend/src/waypoint/backends/claude_tty/plugin.py)
  — the Claude agent composed over the tty-tail transport.
- [`backend/src/waypoint/backends/codex/plugin.py`](../backend/src/waypoint/backends/codex/plugin.py)
  — full reference agent (live model RPC, slash routing, post-launch id capture).
- [`backend/src/waypoint/backends/tmux/plugin.py`](../backend/src/waypoint/backends/tmux/plugin.py)
  — the generic pane wrapper that dispatches the launch contract with no agent
  literals.
- [`packages/web-core/src/backends.ts`](../packages/web-core/src/backends.ts)
  — the catalog hook and capability fallbacks.
- [`packages/web-core/src/events.ts`](../packages/web-core/src/events.ts)
  — `parseEvent` envelope reader.
```
