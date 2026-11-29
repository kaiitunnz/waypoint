# Scheduling Launches and Messages

Two deferred-action command groups run against a live server. `waypoint
schedule ...` launches a **session** later; `waypoint schedule message ...`
sends a **message** to an existing session later. Both persist across restarts
and fire from the server's scheduler, not the CLI process — the shell that
created them can exit. The scheduler can be held
(see Holding automatic delivery).

## Timing (both groups)

Every schedule needs at least one of:

- `--scheduled-at <iso8601>` — absolute time. A datetime without a timezone is
  read as UTC.
- `--delay-seconds <n>` — relative to now; must be non-negative.

If both are given, `--scheduled-at` wins and `--delay-seconds` is ignored;
omitting both is an error. A `schedule message` with a past `--scheduled-at` is
rejected, but a `schedule` (session) with a past time is accepted and fires on
the next poll rather than erroring.

## Scheduled sessions

```bash
waypoint schedule list
waypoint schedule create --backend <agent-id> --cwd <path> --delay-seconds 300
waypoint schedule create --backend <agent-id> --cwd <path> --scheduled-at 2026-07-02T09:00:00Z --prompt "start the migration"
waypoint schedule delete <schedule-id>
waypoint schedule clear-history          # drop launched/cancelled/failed records
```

`schedule create` takes the same launch options as `waypoint sessions start`
(`--backend`, `--cwd`, `--transport`, `--title`, `--model`, `--effort`,
`--permission-mode`, and trailing `args`); see `references/sessions-launch.md`
for what they mean and how to pick a transport. `--prompt` is specific to
`schedule create` — it sets the session's initial prompt on launch, which a
manual `sessions start` has no flag for. A record moves `pending → launched |
cancelled | failed`; once launched it carries the new `session_id`, and a
`failure_reason` on failure. A launch whose prompt is typed and not submitted is
`failed`; its `failure_reason` names the launched session.

`schedule create` also honors `--preset <id-or-name>` (and `--no-preset` to skip
the default) exactly like `sessions start` — the preset supplies the launch
defaults, and `--backend` becomes optional when it does (`--cwd` is never a
preset field, so keep passing it); see the Presets subsection in
`references/sessions-launch.md`. A preset carries only launch defaults, **not**
the schedule's initial `--prompt` or its `--scheduled-at` / `--delay-seconds`
timing — set those on `schedule create` itself.

## Scheduled messages

```bash
waypoint schedule message list
waypoint schedule message list --session-id <session-id>
waypoint schedule message create <session-id> "ping the reviewer" --delay-seconds 600
waypoint schedule message create <session-id> "run the suite" --scheduled-at 2026-07-02T09:00:00Z
waypoint schedule message create <session-id> "draft only" --no-submit
waypoint schedule message send-now <schedule-id>
waypoint schedule message delete <schedule-id>
waypoint schedule message clear-history [--session-id <session-id>]
```

The target session must already exist. `--no-submit` queues the text into the
session's input without auto-submitting it (the default submits). A record moves
`pending → sent | cancelled | failed`.

`send-now` delivers a pending message immediately. A one-time or when-idle
message becomes `sent`, with the delivery time as its `scheduled_at`; a recurring
one delivers a single occurrence and keeps its next run. The response's `held`
is true when the session held the message (Focus, an open dialog, a restore,
another message's text in its input). A
message that already ran, was cancelled or is being sent is refused (409), and a
refused delivery leaves the message pending, except as below. A message can't be
deleted while it is being sent (409).

A message that fails with the unsubmitted-input `409`
(`references/sessions-steer.md`), by `send-now` or by its timing, moves to the
session's held messages as `unsent`. A one-time or when-idle message becomes
`failed`; a recurring one records a failed run. Release or cancel the held copy
instead of scheduling the message again.

While the input holds another message's text, a due message is held and counts as
sent: a one-time or when-idle message becomes `sent`, and a recurring one records
a sent run. It goes out by itself once the input is clear and the session is idle.

## Send at the next idle point

Instead of a clock time, a message can wait until the target session is next
idle — for a follow-up that should be considered only after the current turn
finishes, rather than interrupting it.

```bash
waypoint schedule message create <session-id> "run the focused tests" --when-idle --idle-batch with-previous
waypoint schedule message create <session-id> "review the result after that" --when-idle --idle-batch next-cycle
```

`--when-idle` holds the message until the session's canonical status is `idle`,
delivering immediately when it already is. It is mutually exclusive with every
timing flag (`--delay-seconds`, `--scheduled-at`, `--cron`, `--timezone`,
`--start-at`); `--idle-batch` requires `--when-idle`.

Delivery is server-owned and FIFO by batch. `--idle-batch` chooses which batch
this message joins:

- `with-previous` — join the imminent next-idle batch (or start it when none is
  pending). All messages in a batch are offered together at that one idle point,
  in creation order.
- `next-cycle` (default) — queue a batch after the current one, so it waits for
  the *following* idle point. Requested while the session is already idle, it
  waits for the next fresh idle transition rather than the current one.

`idle` is never `waiting_input`: an approval or question is not a safe idle
point and never receives a queued message. A message for an `exited`/`error`
session is refused (409). Pending idle records show as **When idle** in the
schedule dock and panel — their listed timestamp is the enqueue time, not a
delivery estimate. Once sent or failed at delivery, one lists that time.

## Holding automatic delivery

```bash
waypoint schedule hold
waypoint schedule resume
waypoint schedule list    # `scheduler` carries the state
```

While held, the scheduler and the held message queue deliver nothing on their
own:

- No scheduled launch or message fires: one-time, recurring or `--when-idle`.
  No recurring occurrence is claimed or advanced.
- No held session message goes out on its own, whatever its origin or
  `hold_reason` (`references/sessions-steer.md`), and board and inbox wakes are
  queued with them.

The telemetry digest and notifications run as usual.

Creating and deleting schedules works as usual, and explicit sends still go out:
`sessions send`, `sessions held release` and `release-all`, and
`schedule message send-now`, which also consumes a due recurring occurrence. A
send that has to queue, including one behind messages queued for a dialog or
restore, stays queued until it is released or the hold ends. A launch or delivery
already under way when the hold is made completes, including a due message the
scheduler has picked up that is waiting for an earlier send to its session.

`resume` delivers by the normal rules: overdue one-time items fire, a recurring
occurrence missed by more than 60 s is skipped, and held messages go out as they
usually would. The hold is stored in the database and lasts across backend
restarts until `resume`.

`schedule list`, `schedule message list`, `hold` and `resume` report the state
under `scheduler`:

```json
{"held": true, "since": "2026-07-02T09:00:00Z", "reason": "startup",
 "note": "restored from the 08:00 copy", "paused": ["schedules", "held_messages"]}
```

`reason` is `command` (`schedule hold`) or `startup` (a start request file).

### Starting the backend held

Write a file named `hold-scheduler-on-next-start` into the backend's data
directory before the start. That directory is `data_dir`; under `waypointctl` it
is `WAYPOINT_STACK_BACKEND_DATA_DIR`, by default `~/.waypoint/backend-data`,
whatever `data_dir` the YAML names.

The backend starts held, keeps the file's text as the `note` and deletes the
file. The file asks for a hold once, and the hold lasts until `resume`. A hold
already in the database keeps its `since` and `reason` and takes the note.

## Notes

- Prefer JSON output and read back the assigned schedule id from the response
  rather than assuming it.
- `clear-history` only removes terminal records (launched/sent/cancelled/
  failed); it never cancels a pending one — use `delete` for that.
- `waypoint reset` wipes schedules along with other runtime data (see
  `references/destructive-ops.md`).
- Run `waypoint help` for the exact installed flag surface rather than trusting
  the lists here.
