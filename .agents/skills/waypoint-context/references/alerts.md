# On an alert

Alerts read `[ctx-watch target=<sid> ... cycle=<id> level=<level> [refill-fast]] ...`. First run `waypoint sessions watch status <sid>`. Ignore the alert if its cycle is not `cycle_id` or `phase.phase` is `user-held`. Also ignore a threshold or reminder alert while `pair_running` is true, or when `phase.phase` is `compacting` and the alert has no `refill-fast` tag: a compaction is already on its way.

Then act on the target's **current** state; the first matching bullet wins. A target at `waiting_input` with `awaiting_answer` counts as idle.

- **Target at `interrupted` or `error`, or at `waiting_input` without `awaiting_answer`** → read its events. If it sits at its prompt and compacting loses nothing, act on the bullets below with `--force` on `park` and `compact`; otherwise tell the human.
- **`pair-failed`, `pair-held` or `pair-stalled`** → follow "When a pair does not finish" in [`compaction.md`](compaction.md).
- **Idle target, `phase.phase` `parking`** → it parked: run `compact` with `phase.grounding`.
- **`refill-fast`** → read `compaction.noted_at`.
  - Empty and a `pair-held` earlier in this cycle: its messages may still be queued. Tell the human and send nothing.
  - Empty and the target busy: its `/compact` may still be queued. Wait for the turn to end and re-check.
  - Empty and the target idle: the compaction failed. Run `compact` again.
  - Set: grounding alone refills the window, so compacting again would loop. At `second`, run `park --level second` and wait for the target to park. Set `user-held` and tell the human the usage and the choice: raise the thresholds or slim the notes.
- **Idle target, otherwise** → a natural stop. Set `phase deferred` and handle the stop normally. Compact only when you re-drive it (below).
- **`first` (or its reminder), target running** → read its recent work (`waypoint sessions output <sid> --messages 20 --text`) and its notes.
  - Finishing very soon, with the last step of a unit that ends in a stop it will report → set `phase deferred` and leave it.
  - Otherwise → run `park <sid> --level first`: it asks the target to find a checkpoint, update its notes and park, and records `parking` with grounding `proceed`.
- **`second` (or its reminder), target running** → run `park <sid> --level second`: it asks the target to stop now and park, and records `parking` with grounding `proceed`.

A park request names the notes when `config.handoff` is set. Ping from the target once parked: that is the idle target above.

## Re-drive

Before sending a watched target follow-up work, check its usage in `status`. At or above the first threshold:

1. Write the follow-up into your own notes.
2. Run `park <sid> --level redrive`: it asks the target to update its notes and park, and records `parking` with grounding `park`.
3. Run `compact --grounding park` on its ping.
4. Send the follow-up once the target has run a turn after the compaction note.

## Your own session

The same decisions apply when you are the target (`start <your sid>`). Compacting yourself is in [`compaction.md`](compaction.md). A `deferred` lead whose new turn starts at or above the first threshold records the incoming message in its notes and compacts itself with `proceed`.
