# Compaction

A compaction is a pair of messages: `/compact` (the compact command the agent declares; `status` prints it), then a grounding message that starts the session working again (`Ground yourself comprehensively and proceed`, or `... and park`; with `--handoff`, it re-reads the notes first). A watch can override the grounding with `--prompt grounding=...`.

## Compacting another session

```
waypoint sessions watch compact <sid> --grounding proceed|park
```

Use `phase.grounding` as recorded by `phase` or `park`. If `compaction.noted_at` is set, the target has compacted since the compaction began (since it parked, when only a park was sent): pass `--grounding-only`.

`compact` refuses a target at `interrupted` or `error`, or at `waiting_input` unless `awaiting_answer` is true. Read its events (`waypoint sessions events <sid> --compact --messages 30`): when it sits at its prompt and compacting loses nothing, such as a turn ended by an interrupt, re-run with `--force`; otherwise tell the human. A target at `waiting_input` with `awaiting_answer` counts as idle below. The pair goes out by what the target's transport can do:

- **A transport that queues `/compact` until the turn ends** has it sent at once, so a refusal fails the command. An idle target gets the grounding right after it. A running turn would consume plain text, so the backend sends that target's grounding once the turn has ended.
- **Any other transport** can't queue it, so `compact` returns at once and the backend sends both: `/compact` once the target is idle and quiet, then the grounding once the compaction has ended. Focus counts as not ready.

With `park`, wait until the target has run a turn after the compaction note before sending follow-up work. With `proceed`, you are done.

A refusal that names seconds left means a pair has just gone out: wait, then re-run only if it is still needed, or with `--force` once the events show it is. `/compact not confirmed (send: unknown)` may still have landed: read the events, then run `compact --grounding-only` if it did, or the same `compact` if it did not. `--force` also replaces a pair in flight that you no longer want.

## When a pair does not finish

A busy target may still have `/compact` queued behind its turn: wait for the turn to end before acting on any of these.

- **`pair-failed`, nothing went out** → act on the reason it names.
  - The phase changed: you decided otherwise, or the target compacted on its own and the watch re-armed. Compact again only if `status` still shows usage at the first threshold and you still want to.
  - Any other reason: run the same `compact` once the target is idle.
- **`pair-failed`, `/compact went out` or something that `may or may not have gone out`** → read the events as under `pair-stalled`.
- **`pair-held`** → the messages are queued: the target is in Focus, on a dialog or being restored, or the scheduler is held with messages still queued for a dialog or restore. Tell the human to release any still queued once its turn has ended, and leave the queue alone.
- **`pair-stalled`** (the phase stayed `compacting` for 10 minutes with the target idle) → read `waypoint sessions events <sid> --compact --messages 30`.
  - `pair_running` is true → the grounding is on its way. Leave it.
  - A `pair-held` earlier in this cycle → its message may still be queued. Tell the human and send nothing.
  - `compaction.noted_at` is empty → `compact`.
  - A compaction but no turn after it → `compact --grounding-only`.
  - A second stall in one cycle → set `phase user-held` and tell the human.

## Compacting yourself

This needs a watch on your own session (`start <your sid>`). `waypoint sessions watch status <your sid>` prints the exact `self_compact_command`.

1. Finish the unit of work.
2. Update your notes, with any pending message or follow-up.
3. Make `self_compact_command`, exactly as printed, your final tool call. Use `--grounding park` instead of `proceed` when your next step is to wait for input.
4. End the turn with one short line.

On a transport that queues `/compact`, the command sends it at once, so a refusal fails the tool call: read the error and carry on working. Elsewhere the backend sends the pair after your turn.

**Permission.** A session sending itself messages is the human's call. Claude Code's auto mode denies it unless the human has allowed this exact command: `status` also prints the `allow_rule` that goes in their settings. Show them the rule and let them decide. On a denial, tell the human and ask them to add the rule or run `/compact` themselves, then carry on with your work until they do. A denial stands whatever the route, so `compact` refuses your own session.
