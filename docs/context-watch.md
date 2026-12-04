# Context watch

A context watch keeps a long-running session from filling its context window. The Waypoint backend watches the session (the **target**) and messages a **lead** session when the target's context usage crosses a threshold. The lead parks the target at a checkpoint and has the backend compact it. The agent-facing procedure is the [`waypoint-context`](../.agents/skills/waypoint-context/SKILL.md) skill; this page describes the subsystem.

A watch is one durable row per target. It survives compactions, restarts of either session, backend restarts and box moves, and ends with `stop` or when its target is deleted.

## Model

| Part | Meaning |
| --- | --- |
| Target | The watched session. One watch per target. |
| Lead | The session that receives the alerts. It defaults to the caller. A watch on the lead's own session alerts itself. |
| Config | `first` and `second` thresholds (defaults 0.60 and 0.70, `0 < first < second < 1`), an optional `handoff` notes path, and per-watch prompt overrides. |
| Level | The highest threshold alerted in the current cycle: `armed`, `first` or `second`. |
| Phase | The lead's decision: `normal`, `deferred`, `parking`, `compacting` or `user-held`, with the `grounding` (`proceed` or `park`) the compaction will end with. |
| Cycle | Ends when the target compacts and its usage drops; the watch then re-arms and a phase decided in the old cycle lapses. `user-held` lasts until the lead clears it. |
| Pair | A compaction in flight: `/compact`, then the grounding message. |

The target's usage is its latest context reading (`context_usage` on the session record). The first alert goes out when the reading reaches `first`, the second at `second`. A reminder follows every 15 minutes while the level is above `armed` and the phase is `normal`. An alert within 30 minutes of a compaction, or while the phase is `compacting`, carries `refill-fast`: grounding alone refilled the window, so compacting again would loop.

### Alerts

An alert is a message to the lead from the backend, through the same held-message path as any other agent message, so a lead in Focus or on a dialog receives it when released. It begins with a fixed header the lead parses and ends with a body that can be overridden:

```
[ctx-watch target=<sid> "<title>" cycle=<id> level=<level> [refill-fast]] <body>
```

The backend also alerts the lead when a pair fails (`pair-failed`), is queued behind a dialog or Focus (`pair-held`), or leaves the phase at `compacting` for 10 minutes with an idle target (`pair-stalled`). A threshold alert that cannot be delivered is retried every minute. Delivery is at least once across a backend crash.

If the lead exits or is deleted, the watch stays with `lead_gone` set and alerts are not sent; `set --lead` re-points it, and a lead that returns receives the alert it missed.

### Prompts

Each text a watch sends has a default and can be overridden per watch with `--prompt NAME=TEXT` or `NAME=@file`:

| Name | Sent to | Text |
| --- | --- | --- |
| `alert` | lead | The body of a threshold or reminder alert. |
| `pair_alert` | lead | The body of a `pair-failed`, `pair-held` or `pair-stalled` alert. |
| `grounding` | target | The message after `/compact`. |
| `park_first`, `park_second`, `park_redrive` | target | The park requests of `park --level first`, `second` and `redrive`. |

A template takes bare `{name}` placeholders (listed by `status`) and `{{`, `}}` for braces, up to 2000 characters. The `[ctx-watch ...]` header is never overridable. Park requests carry a `[wp-msg from=<lead> reply-to=<lead>]` header so the target reads them as the lead's and replies to it.

## Compaction

`compact` delivers the pair with the grounding the lead chose. What it does depends on the target's agent and transport (see "Context compaction" in [`coding_agent_plugins.md`](coding_agent_plugins.md)):

- A transport that queues `/compact` behind a running turn gets it at once; an idle target gets the grounding right after it, and a running turn's grounding is sent once the turn ends.
- Any other transport gets both messages from the backend: `/compact` once the target is idle and quiet, then the grounding once the compaction has ended.
- The backend gives up on a pair after 10 minutes (6 hours once `/compact` is queued behind a turn) and alerts the lead with `pair-failed`.

`park` sends one of the three park requests and records the phase `parking` with its grounding in one step. A phase and the pair state are persisted before each send, so a backend restart that finds a send in flight reports `pair-failed` rather than resending a `/compact` that may have landed.

A session can compact itself with `self-compact`, which takes only its own id from the environment and sends the pair after its turn.

## Evaluation

Nothing polls. `Storage` reports every committed write that can change a session's status, `awaiting_answer` flag, focus or context usage to one listener, which may run on a worker thread. The listener does a dictionary lookup on the session id and returns for any session without a watch. For a watched session it filters out writes that cannot matter (a reading below the threshold on an armed watch, status changes while nothing is under way), then hands the session to a single consumer task on the event loop, coalescing a burst of writes into one evaluation.

The consumer runs a pure state machine (`context_watch/machine.py`) that returns the effects to run (alerts and sends) and the next wake time. Effects run one at a time per watch. The watch is saved and the session's state published only when the watch changed, and a transition publishes `session_state` for that session without rebroadcasting the session list. A timer exists for a watch only while it has a deadline: a reminder, a pair step, a retry.

## Storage

The `context_watches` table holds, per target, the lead, the config JSON and the state JSON, with wall-clock times so a restart resumes them. A watch is loaded and its pending deadlines rearmed at startup, and deleting a session deletes its watch. A watch is not inherited by a fork, clone or replacement session; a reattached or resumed session keeps its id and its watch.

A watched session's record carries a `context_watch` summary: the lead, thresholds, handoff, phase, level, `pair_running`, `lead_gone`, the names of overridden prompts and the time of the last alert. Clients render the watch from it.

## API

All routes need the API token.

| Route | Purpose |
| --- | --- |
| `POST /api/sessions/{id}/context-watch` | Start a watch. |
| `GET /api/sessions/{id}/context-watch` | The watch status: config, state, usage, the target's status, `compaction.noted_at`, prompts and the recent log. |
| `PATCH /api/sessions/{id}/context-watch` | Change the lead, thresholds, handoff or prompts. |
| `DELETE /api/sessions/{id}/context-watch` | Stop the watch. |
| `PUT /api/sessions/{id}/context-watch/phase` | Record a phase. |
| `POST /api/sessions/{id}/context-watch/park` | Send a park request and record it. |
| `POST /api/sessions/{id}/context-watch/compact` | Send the compaction pair. |
| `GET /api/context-watches?lead=` | The watches a lead has. |

A hold (`phase user-held`) is refused with 409 while a pair is in flight. `park` is refused while a pair is in flight, and for a stopped or exited target.

## CLI

```
waypoint sessions watch start <sid> [--lead <sid>] [--first X --second Y] [--handoff <notes>] [--prompt NAME=TEXT|@file ...]
waypoint sessions watch status [<sid>] [--all-leads]
waypoint sessions watch set <sid> [--lead <sid>] [--first X --second Y] [--handoff <notes> | --no-handoff] [--prompt ...] [--clear-prompt NAME ...]
waypoint sessions watch phase <sid> <phase> [--grounding proceed|park]
waypoint sessions watch park <sid> --level first|second|redrive
waypoint sessions watch compact <sid> --grounding proceed|park [--grounding-only]
waypoint sessions watch self-compact --grounding proceed|park
waypoint sessions watch stop <sid> | --all
waypoint sessions start ... --watch-context [--watch-first X --watch-second Y --watch-handoff <notes>]
```

`--watch-context` arms the watch on the new session with the spawner as lead; a relative `--watch-handoff` resolves against the new session's working directory. If the watch cannot be armed the session is already running, so the command prints its id and exits non-zero.

`self-compact` is its own subcommand so one narrow permission rule covers it (`Bash(waypoint sessions watch self-compact:*)`); `status` on the caller's own watch prints that rule and the exact command.

## Performance

A session without a watch pays one dictionary lookup on a write. A watched session is evaluated only when its usage, status, `awaiting_answer` or focus changes, and a write is persisted or published only on a transition. The session list carries no watch rows beyond the small summary on a watched session's record.
