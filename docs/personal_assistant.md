# Personal assistant

The personal assistant is a single, long-lived conversation thread, separate
from the coding sessions you launch for tasks. Like any session it is an
(agent, transport) pair — a coding agent driven over a chosen interface — but
it is created and kept alive by the runtime, reachable from a dedicated page in
the app. Use it to ask about the host machine, to ground questions in your
running Waypoint sessions, and to spin up or steer those sessions on your
behalf.

It is not a new backend — it reuses the existing plugin, runtime, storage, and
streaming machinery. Its only distinguishing traits are a dedicated session
`source`, deletion/termination protection, and the out-of-band tooling
described below.

## Enabling it

Add an `assistant` block to `waypoint.yaml` (see `backend/waypoint.example.yaml`):

```yaml
assistant:
  enabled: true                       # omit the whole block to disable
  backend: claude_code                # defaults to `default_backend`
  account_profile_id: work            # named account/config profile for first creation
  transport: claude_cli               # the agent's default interface if unset
  model: opus                         # must exist in the backend's catalogue
  effort: high                        # ignored by backends without an effort knob
  permission_mode: bypassPermissions  # see the security note below
```

`backend`, `account_profile_id`, `transport`, `model`, `effort`, and
`permission_mode` seed the thread; they can be changed live from the assistant
page, so treat them as defaults rather than a lockdown. The profile selects the
backend's named config/account root and is validated like any other session
launch. `transport` must be one of the agent's supported interfaces; omitting it
uses the agent's default (the Emulated chat interface for Claude Code). The
block is enabled by default when present — set `enabled: false` to keep the
config but turn the assistant off.

The assistant always runs in a managed working directory (`<data_dir>/assistant`),
so it has no `cwd` setting. The runtime links repo-tracked assistant assets into
that directory: `AGENTS.md`, `CLAUDE.md`, `.agents/skills`, `.claude/skills`,
and `.codex/skills`. The bootstrap files stay small and point the agent at the
local `waypoint` and `waypointctl` skills, which hold the detailed operational
workflows. There is no visible bootstrap message in the transcript. The working
directory is only a scratch cwd; shell access reaches the whole host, so host
inspection is unaffected.

## Lifecycle

- The assistant is set up in the background. Until that finishes, attach and
  reconnect return `409`. Once the setup is launching a new
  thread, so do reset and terminate, and messages to the thread being replaced.
- Reset, attach, terminate and reattach run one after another, each on the thread
  that is current when its turn comes. An attach holds up none of them while it
  imports its thread, and terminate cancels a reattach's restore as it does any
  session's. A reset gives a new thread without a terminal pane
  `session_restore_timeout_seconds` to start, then returns `504` and leaves the
  assistant as it was.
- A reset or attach stops the replaced thread once the new one is the
  assistant, and answers when that stop ends; a hung stop holds up no other
  call. A terminate whose stop outlasts `session_restore_timeout_seconds`
  returns `504` while the stop goes on, and the thread is exited once it ends,
  also where a reconnect began that stop. A reconnect meanwhile waits for it,
  then returns `409` if it is still running.
- On startup the runtime refreshes the assistant workspace asset links, then
  reuses the assistant thread that lives in the managed workspace,
  **regardless of its agent or interface**. The thread is the source of truth,
  so an agent and interface chosen from the UI survive a redeploy. The
  `assistant` block in `waypoint.yaml` only seeds the *first* creation; editing
  `assistant.backend` / `assistant.transport` later has no effect while a thread
  exists — clear the context to re-seed.
- A thread in `error` is kept: reconnect it, or clear the context to replace it.
  A pane-backed thread (Emulated or Terminal) cannot relaunch and is replaced.
- With no thread, or one that exited or errored in a pane, a fresh thread is
  created from the `waypoint.yaml` defaults. If that launch fails, the previous
  thread stays the assistant. A launch without a terminal pane fails after
  `session_restore_timeout_seconds`.
- The assistant cannot be **deleted**, and the generic session terminate/delete
  endpoints reject it (it is a protected singleton).

### Controls (assistant page)

Both apps serve the assistant at `/assistant`, as the session screen of the
current thread, so the transcript, composer, terminal view, attachments,
workspace, usage and approvals work as they do for any session.

**Session settings** is the full editor for the assistant. It applies the staged
changes in one operation: title, tuning (model / effort / permission mode),
account profile, and usage limit source. A change that needs a restart resumes
the same singleton. Changing the agent or interface, or resuming a thread,
replaces it (the reset/attach lifecycle) and carries a chosen usage limit source.
A warning states any restart or interrupt before Apply.

- **Agent / Interface** — start a fresh thread on a different coding agent or
  interface. Another agent starts on its default model, effort, and permission
  mode, and on its default interface unless you pick one. Another interface of
  the same agent keeps the current model, effort, and permission mode.
- **Resume thread** — attach the assistant to an existing backend-native thread
  (one discovered by the chosen agent and account, for an agent that supports
  thread discovery and import). The thread is imported as-is over the agent's
  native interface: it resumes its own conversation and working directory, so the
  assistant charter — which lives in the managed workspace — does **not** apply,
  and the **Interface** picker does not.
- **Account** — on its own, restart and resume the current assistant
  conversation under a different named profile, as for any running session.
- **Model / effort / permission mode** — applied live to the running thread; no
  context is lost.

Lifecycle actions (Clear context and Terminate ask first):

- **Clear context** — start a fresh thread on the same agent and interface,
  keeping the live model/effort/permission mode, account profile, and usage
  limit source.
- **Terminate / Reconnect** (**Reattach** in v1) — stop the thread (keeping it
  the pinned singleton) and later revive the same conversation. Reconnect is
  offered only when the backend can resume after exit; sending a message also
  revives such a thread.

Switching agent or interface, attaching a thread, and clearing context all
replace the current conversation: the previous thread is **demoted to an
ordinary stopped session** (its transcript is preserved and it becomes
deletable), never destroyed.

An empty conversation offers starter prompts that send on a tap. `/new` and
`/fork` typed to the assistant go to the agent as text, except `/new` in v1's
Terminal view, which the server refuses for the assistant.

In **v2**:

- Settings is the side pane's Settings tab, or Settings in the phone's session
  sheet. Clear context, Terminate and Reconnect are at the foot of the pane, in
  the header's ⋯ menu and in the phone's session sheet.
- Reconnect, and an Apply that replaces the conversation, ask first.
- While a switch is staged, Account lists the replacement's profiles.
- While the assistant is stopped, a strip above the composer offers Reconnect,
  or Clear context where the thread cannot be revived.
- For a new conversation on another account of the same agent, change the
  Account and then clear the context.
- The unsent message stays in the box when the conversation is replaced, and the
  page follows a replacement made from another window or device. Files waiting in
  the box belong to the old conversation and are not carried over.

In **v1**:

- Session settings, Clear context and Terminate / Reattach are in the composer's
  `+` menu.
- The **settings popover** (⚙, next to the composer) is a quick-tuning shortcut.
  Changing the agent, the interface or the **New conversation account**, or
  picking a thread there, asks for an inline confirm.

A terminated assistant survives reattach only within the running deployment; a
redeploy cannot reattach an exited thread, so it demotes that thread to a normal
stopped session and creates a fresh assistant. Likewise, an attached thread
lives outside the managed workspace, so a redeploy will not re-adopt it — it is
demoted and a fresh assistant is created from the `waypoint.yaml` defaults.

Both the Waypoint session id and the backend-native thread id (e.g. the value
for `claude --resume`) are surfaced on the assistant page and via `/api/me`, so
the thread can be recovered outside the app if needed.

Asset updates do **not** recreate or demote the live assistant. Backends are
expected to pick up updated `AGENTS.md`, `CLAUDE.md`, and skill files from the
workspace themselves.

## Managing sessions: the `waypoint sessions` CLI

The `waypoint` skill is the authoritative assistant workflow for this CLI.
At a high level, the assistant manages your coding sessions through the
`waypoint` CLI, which talks to the running server over HTTP:

```
waypoint sessions list
waypoint sessions show <id>
waypoint sessions events <id> [--messages N] [--before-sequence S]
waypoint sessions start --backend <id> --cwd <path> [--model M] [--effort E]
waypoint sessions send <id> <text>
waypoint sessions settings <id> [--title T] [--model M] [--effort E] [--account-profile P] [--restart] [--dry-run]
waypoint sessions interrupt|terminate <id>
waypoint sessions approve <id> <decision> [--text T] [--approval-id A]
```

Output is JSON. The same `WaypointClient` (in `waypoint.client`) backs the CLI
and can be imported directly.

`sessions settings` changes a non-assistant session's settings from the same
capability-aware plan as the web editor. A restart-required change is refused
without `--restart` (exit `4`, no mutation); inspect the plan with `--dry-run`
first, then re-run with `--restart`. See the `waypoint` skill's
`sessions-settings` reference.

### Authentication

`waypoint serve` writes a token to `<data_dir>/cli-token` (mode `0600`) on
startup. The CLI resolves auth in order: the `WAYPOINT_TOKEN` env var, that
token file, then a password login (`WAYPOINT_PASSWORD` or the configured
password), caching the result back to the file. A running backend keeps the
file valid, and a token it refuses gives way to the one in the file. On the same
host the assistant needs no secret — it reads the token file.

Sessions do not inherit the password or Waypoint's tokens; see
[what agent sessions inherit](../README.md#what-agent-sessions-inherit).

## Security

The assistant is high-privilege: it has shell access to the host (to answer
environment questions) and can create, message, and terminate other agent
sessions. Run it in an autonomous `permission_mode` so it isn't blocked on
per-action approvals — but understand the blast radius before exposing the
service beyond localhost. The `cli-token` file grants full API access,
equivalent to the password; treat it as a secret.
