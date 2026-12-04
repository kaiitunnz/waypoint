---
name: waypoint-context
description: Use when a Waypoint session — your own, one you spawned, or one the user named — is long-running and should compact its context at a checkpoint, before the harness's auto-compaction fires. A context watch kept by the Waypoint backend alerts a lead at usage thresholds; the lead parks the session and compacts it.
---

# Waypoint Context

The Waypoint backend keeps a **context watch** on a session, the **target**. It messages the watch's **lead** when the target's context usage crosses the first threshold, then the second (defaults 60% / 70% of the window). The lead parks the target at a checkpoint with its notes written, then compacts it.

**Notes** are whatever durable record the target needs to resume: its project's handoff or plan file, or the file named with `--handoff`. A target with no notes still has its compaction summary.

One watch per target. A fork, a clone or a replacement session needs its own; a reattached or resumed session keeps its id and its watch. The watch lives in the backend's database, so it survives compactions, restarts of either session, backend restarts and box moves. It ends with `stop`, or when its target is deleted. If the lead exits or is deleted, the watch stays: `lead_gone` is true, alerts are not delivered, and `set --lead` re-points it (a lead that returns gets the alert it missed).

## Ownership

Compacting interrupts a session's work. Watch only your own session, a session you spawned, or one the user named; to manage anyone else's context, ask the user first. Stop a watch early only when the user asks.

## Commands

`waypoint sessions watch …` prints JSON. `<sid>` is the target.

```
waypoint sessions watch start <sid> [--lead <sid>] [--first 0.6 --second 0.7] [--handoff <notes>] [--prompt NAME=TEXT|@file ...]
waypoint sessions watch status [<sid>] [--all-leads]
waypoint sessions watch set <sid> [--lead <sid>] [--first X --second Y] [--handoff <notes> | --no-handoff] [--prompt NAME=TEXT|@file ...] [--clear-prompt NAME ...]
waypoint sessions watch phase <sid> <normal|deferred|parking|compacting|user-held> [--grounding proceed|park]
waypoint sessions watch park <sid> --level first|second|redrive
waypoint sessions watch compact <sid> --grounding proceed|park [--grounding-only]
waypoint sessions watch self-compact --grounding proceed|park
waypoint sessions watch stop <sid>          # or --all, which covers the watches you lead
waypoint sessions start ... --watch-context [--watch-first X --watch-second Y --watch-handoff <notes>]
```

`--lead` defaults to your own session. `status` without a `<sid>` and `stop --all` cover the watches you lead unless you pass `--all-leads`. `status <sid>` prints one object, else an array. Fields you act on: `phase.phase`, `phase.grounding`, `level`, `cycle_id`, `pair_running`, `lead_gone`, `status`, `awaiting_answer`, `usage.pct`, `config`, `compaction.noted_at` and `recent_log`.

`--watch-context` on `sessions start` arms a watch on the new session with you as lead. A relative `--watch-handoff` resolves against the new session's working directory. If the watch cannot be armed, the session is already running: the command prints its id and exits non-zero; arm it with `start`.

Watching your own session on Claude Code: `status` prints a `self_compact_command` and an `allow_rule`. Show the rule to the user right away, because auto mode denies `self-compact` until they add it.

Record every decision with `phase`, or with `park`, which sends the request and records it in one step: the phase is what a compacted lead resumes from. A phase lapses on its own once the watch re-arms after a compaction, or when the target exits; `user-held` lasts until you clear it with `phase normal`. A hold is refused while a compaction pair is in flight (`pair_running`).

## Prompts

The texts a watch sends have defaults and can be overridden per watch with `--prompt NAME=TEXT` (or `NAME=@file`). Placeholders are `{name}`; `{{` and `}}` escape braces; `status` lists each prompt with its placeholders and whether it is overridden. The `[ctx-watch ...]` header of an alert is always the backend's, so alerts keep their shape.

| Name | Sent to | What it is |
| --- | --- | --- |
| `alert` | lead | the body of a threshold or reminder alert |
| `pair_alert` | lead | the body of a `pair-failed`, `pair-held` or `pair-stalled` alert |
| `grounding` | target | the message after `/compact` |
| `park_first`, `park_second`, `park_redrive` | target | the park requests `park --level` sends |

## Backends

Claude Code, Codex and opencode sessions can all be targets. tmux sessions rarely report usage, and `compact` refuses them. Lead a sandboxed Codex session from another session: its shell can't reach the `waypoint` API.

## Next

- An alert tagged `[ctx-watch ...]` arrived, or you are about to send follow-up work to a watched target: follow [`references/alerts.md`](references/alerts.md).
- You are compacting a session, compacting yourself, or a pair did not finish: follow [`references/compaction.md`](references/compaction.md).
