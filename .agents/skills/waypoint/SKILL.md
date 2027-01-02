---
name: waypoint
description: Use when managing Waypoint coding sessions through the `waypoint` CLI, including listing sessions, reading transcripts, launching agents, discovering available models, sending messages, showing the human files or pictures in the chat, scheduling session launches or messages, approvals, answering questions, interrupts, termination, freeing database space, doctor output, auth, or runtime reset decisions.
argument-hint: "[request]"
---

# Waypoint Sessions

Use this skill for the `waypoint` backend CLI, which manages sessions on a
running Waypoint server.

Run `waypoint help` to dump the entire CLI surface — every nested command, its
arguments, and its options — in one call (`waypoint help --json` for structured
output). `--json` is **not** a universal flag: most commands already emit JSON by
default and take no `--json`, and only a few — `help`, `board read`/`board log`,
`sessions import` — accept an explicit one. `waypoint help` is generated directly
from the command definitions, so it is ground truth for the installed version and
never drifts. Prefer it over running
`--help` at each nested level, and defer to it for exact flags rather than
trusting any flag list reproduced in this skill.

## Common Routing

- Read session state or transcript: see `references/sessions-read.md`; list importable threads with `waypoint backends threads <backend>`, import one with `waypoint sessions import <backend> --thread-id <id>` (replays the thread's prior conversation into the new session by default; pass `--no-import-history` to start empty), or pipe just the assistant text with `waypoint sessions output <session-id> --text`.
- Reach a session on another server the human has linked (`<id>@<server>`,
  `waypoint servers list`): see `references/linked-servers.md`.
- Launch a new coding agent, or attach an existing tmux pane as a session
  (`sessions attach-tmux`): see `references/sessions-launch.md`.
- Fork or clone a session, revive an exited one (`reattach`, `resume`), or
  search exited sessions (`history`): see `references/sessions-lifecycle.md`.
- Keep a long-running session from filling its context window (watch usage, park at a checkpoint, compact): the `waypoint-context` skill.
- Discover the backend ids and the models/efforts each offers: `waypoint
  backends` and `waypoint models [backend]` (see `references/sessions-launch.md`).
- Send messages, run a shell command in a session (`sessions shell`), release
  or cancel held messages, interrupt running work, or terminate sessions: see
  `references/sessions-steer.md`.
- Change a session's settings (title, permission mode, model/effort, account
  profile, launch args/config/env, usage source) with `waypoint sessions
  settings` — non-interactive, and refuses a restart-required plan without
  `--restart` (exit 4): see `references/sessions-settings.md`.
- Schedule a session launch or a message for later (deferred, server-side), or
  hold and resume what the scheduler and held queue deliver on their own: see
  `references/scheduling.md`.
- Respond to approval requests, decide a plan, or answer or cancel a session's
  question: see `references/sessions-approvals.md`.
- Reach the **human** — post a message the user triages in the inbox UI (ask a
  question, request an approval, or surface an FYI) and optionally block until
  they answer: see `references/inbox.md`.
- Handle destructive operations such as reset or termination: see
  `references/destructive-ops.md`.
- Free the space the database takes, when it is large or the human asks
  (`waypoint maintenance ...`): see `references/maintenance.md`.
- Diagnose CLI auth/config issues: see `references/auth-config.md`.
- Show the human a file or picture — `sessions post-files` puts it in your own
  chat; `sessions upload` only stores it in a Files panel: see
  `references/artifacts.md`.
- Drive the per-project ticket state machine (`waypoint manager ...`) — config,
  re-anchor, ticket transitions, and prompt-template rendering: see
  `references/manager.md`.
- Check the notification center — channel health and delivery counts (including
  `suppressed`): `waypoint notifications status`.

## Guardrails

- Prefer JSON output from the CLI over inferring session state from memory.
- Confirm before terminating sessions, resetting runtime data, or taking action
  that can discard work.
- Never try to delete or terminate the personal assistant through generic
  session endpoints; it is a protected singleton.
- When reporting status, include concrete session ids and current statuses.
