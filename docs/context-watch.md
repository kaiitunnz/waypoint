# Context watch

A context watch keeps a long-running session from filling its context window. The Waypoint backend watches the session (the **target**) and messages a **lead** session when the target's context usage crosses a threshold. The lead parks the target at a checkpoint and has the backend compact it. The [`waypoint-context`](../.agents/skills/waypoint-context/SKILL.md) skill is the agent-facing procedure.

A watch is one durable row per target. It survives compactions, restarts of either session, backend restarts and box moves, and ends with `stop` or when its target is deleted. A fork, clone or replacement session has no watch; a reattached or resumed session keeps its id and its watch.

## Model

| Part | Meaning |
| --- | --- |
| Target | The watched session. One watch per target. |
| Lead | The session that receives the alerts. A watch on the lead's own session alerts itself. |
| Config | `first` and `second` thresholds (defaults 0.60 and 0.70, `0 < first < second < 1`), an optional `handoff` notes path, and per-watch prompt overrides. |
| Level | The highest threshold alerted in the current cycle: `armed`, `first` or `second`. |
| Phase | The lead's decision: `normal`, `deferred`, `parking`, `compacting` or `user-held`, with the `grounding` (`proceed` or `park`) the compaction ends with. |
| Cycle | Ends when the target compacts and its usage drops below `first`; the watch re-arms and a phase decided in the old cycle lapses. `user-held` lasts until the lead clears it. |
| Pair | A compaction in flight: `/compact`, then the grounding message. |

The first alert goes out when the target's context usage reaches `first`, the second at `second`. A reminder follows every 15 minutes while the level is above `armed` and the phase is `normal`. An alert within 30 minutes of a compaction, or while the phase is `compacting`, carries `refill-fast`: grounding alone refilled the window, so compacting again would loop.

If the lead exits or is deleted, the watch stays with `lead_gone` set and alerts are not delivered. `set --lead` re-points it, and a lead that returns receives the alert it missed.

### Alerts

An alert is a message to the lead through the same path as any other agent message, so a lead in Focus or on a dialog receives it once released. It begins with a header the lead parses:

```
[ctx-watch target=<sid> "<title>" cycle=<id> level=<level> [refill-fast]] <body>
```

`level` is `first`, `second`, `reminder-first`, `reminder-second`, or one of `pair-failed`, `pair-held` (the pair is queued behind a dialog or Focus) and `pair-stalled` (the phase stayed `compacting` for 10 minutes with an idle target). A threshold, reminder or `pair-stalled` alert that cannot be delivered is retried every minute, and is delivered at least once across a backend crash; `pair-failed` and `pair-held` are sent once.

### Prompts

Each text a watch sends has a default and can be overridden per watch with `--prompt NAME=TEXT` or `NAME=@file`:

| Name | Sent to | Text |
| --- | --- | --- |
| `alert` | lead | The body of a threshold, reminder or `pair-stalled` alert. |
| `pair_alert` | lead | The body of a `pair-failed` or `pair-held` alert. |
| `grounding` | target | The message after `/compact`. |
| `park_first`, `park_second`, `park_redrive` | target | The park requests of `park --level first`, `second` and `redrive`. |

A template takes bare `{name}` placeholders (listed by `status`) and `{{`, `}}` for braces, up to 2000 characters. The `[ctx-watch ...]` header is always the backend's. Park requests carry a `[wp-msg from=<lead> reply-to=<lead>]` header, so the target reads them as the lead's and replies to it.

## Compaction

`compact` sends the pair with the grounding the lead chose; `/compact` stands for the compact command the agent declares. How the pair goes out depends on the target's agent and transport (see "Context compaction" in [`coding_agent_plugins.md`](coding_agent_plugins.md)):

- A transport that queues `/compact` behind a running turn gets it at once. An idle target gets the grounding right after it; a running one gets it once the turn ends.
- Any other transport gets both messages from the backend: `/compact` once the target is idle and quiet, then the grounding once the compaction has ended.
- A pair that cannot go out gives up after 10 minutes (6 hours once `/compact` is queued behind a turn), and the lead gets `pair-failed`.

`park` sends one of the three park requests and records the phase `parking` with its grounding.

`compact` is refused for a target at `interrupted` or `error`, or at `waiting_input` without `awaiting_answer`, while a pair is in flight, and within a minute of a pair going out; `park` is refused for a target at `interrupted` or `error` and while a pair is in flight. A command whose own send is unconfirmed (`send: unknown`) fails. `--force` (`force` in the API) goes past each of these for a lead that has inspected the target. Once it takes effect it replaces the pair in flight, and a refused forced command leaves that pair as it was; it takes its own unconfirmed send as sent. Its pair counts the stopped or waiting status the lead inspected as at rest until the target takes a message or leaves that status, so a later stop fails the pair as usual. A forced `self-compact` waits for the caller's turn to end like any other. What a forced command overrode goes to `recent_log` and the backend log. Nothing goes to an exited target, `compact` is refused for a session without a compact command, and a hold (`phase user-held`) is refused with 409 while a pair is in flight. `compact`, `park` and a hold are refused while another `compact` or `park` is still running, and a forced one while a message of the pair in flight is being sent.

`compaction.noted_at` is the time of the newest compaction note among the session's newest 2000 events, counted from when the compaction began, else from when the lead's current decision was made (for a park, when the target parked), and from any time when no decision is in force; empty means no such note, or only one older than those events.

A pair the backend drives is persisted before each message it sends. A restart that finds a send in flight reports `pair-failed` and does not resend.

`self-compact` compacts the caller's own session once its turn ends. It is a separate subcommand so one permission rule covers it: `status` on the caller's own watch prints the exact command and, for an agent that has permission rules (Claude Code does), the rule that allows it.

## Evaluation

Nothing polls. `Storage` reports every committed write that can change a session's status, `awaiting_answer`, focus or context usage to each registered listener. A session without a watch costs one dictionary lookup on a write. A watched session is queued for evaluation only when a write could change what the watch does, and a burst of writes is one evaluation.

Evaluation runs a pure state machine (`context_watch/machine.py`) that returns the messages to send and the next time to look. A timer exists for a watch only while it has a deadline: a reminder, a pair step or a retry. The watch is saved when its state changed, and the session's state is published when its summary changed, without rebroadcasting the session list.

## Storage

The `context_watches` table holds, per target, the config JSON and the state JSON, with wall-clock times so a restart resumes them. Deleting a session deletes its watch.

A watched session's record carries a `context_watch` summary: the lead, thresholds, handoff, phase, level, `pair_running`, `lead_gone`, the names of overridden prompts and the time of the last alert. A watch transition publishes only that session's state, so a session-list frame can lag the summary; a client that needs the current one reads the session's own state.

## API

All routes need the API token.

| Route | Purpose |
| --- | --- |
| `POST /api/sessions/{id}/context-watch` | Start a watch. |
| `GET /api/sessions/{id}/context-watch` | The watch with its target's status and usage, `compaction.noted_at`, prompts and recent log. |
| `PATCH /api/sessions/{id}/context-watch` | Change the lead, thresholds, handoff or prompts. |
| `DELETE /api/sessions/{id}/context-watch` | Stop the watch. |
| `PUT /api/sessions/{id}/context-watch/phase` | Record a phase. |
| `POST /api/sessions/{id}/context-watch/park` | Send a park request and record it. |
| `POST /api/sessions/{id}/context-watch/compact` | Send the pair. |
| `GET /api/context-watches?lead=` | The watches a lead has. |

## CLI

`waypoint sessions watch` has a subcommand for each route, plus `self-compact`; `waypoint sessions watch --help` and the skill list their flags.

`waypoint sessions start --watch-context` arms the watch on the new session with the spawner as lead. A relative `--watch-handoff` resolves against the new session's working directory. Thresholds that cannot work are refused before the session starts. If the watch cannot be armed after the session has started, the command prints the session id and exits non-zero.
