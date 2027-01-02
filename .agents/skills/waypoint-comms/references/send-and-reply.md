# Send and Reply

The `reply-to` field is the contract that decides how the answer comes back.
Set it deliberately and there is exactly one reply path — no double delivery.

- **`reply-to` present** → the receiver **pushes** its answer to that id. Use
  this for async peers, when you do not want to sit and poll.
- **`reply-to` omitted** → the receiver does **not** push; you **pull** the
  answer off its stream when you are ready. Use this when you are blocked
  waiting on the result anyway (e.g. a parent waiting on a child).

Pick one. Do not both set `reply-to` and pull — that is the double-reply that
makes exchanges confusing.

## Frame the message

A send lands in the target's input and is read as a turn, indistinguishable from
a human instruction unless you mark it. Prefix every message with a header line:

```
[wp-msg from=<your-sid> reply-to=<your-sid>] <body>
```

- `from` — your session id, for attribution.
- `reply-to` — where to push the answer. Include it to get a push reply; omit it
  (drop the token entirely) to be pulled instead.

Send it:

```bash
# Push reply wanted — include reply-to:
waypoint sessions send <target-id> "[wp-msg from=$ME reply-to=$ME] Run the backend test suite in /home/me/proj and reply with pass/fail counts."

# Pull instead — omit reply-to:
waypoint sessions send <target-id> "[wp-msg from=$ME] Run the backend test suite in /home/me/proj and report pass/fail counts."
```

`"send": "held"` in the result means the message is queued: the target is in
Focus (its human releases or cancels it), on a dialog, or restoring (delivered
afterwards; after a failed restore, once reconnected). While the scheduler is
held (the `waypoint` skill's `references/scheduling.md`), a queued message waits
for a resume or a release. Expect a delayed reply, or none. To retract it,
`waypoint sessions held cancel <held_message_id>`.

A send that exits 1 with a `409` about the session's input may not have reached
the target; follow the `waypoint` skill's `references/sessions-steer.md` before
sending again.

## Pull: read the target's stream (you omitted `reply-to`)

Poll the target to a settled status, then read its conversational output:

```bash
waypoint sessions show <target-id>     # poll until idle / waiting_input / exited
waypoint sessions output <target-id> --messages 20 --compact
waypoint sessions output <target-id> --messages 20 --text
```

Use `sessions output --compact` for normal structured replies, or `--text` when
you only need assistant text. If the reply seems missing, or the target is
blocked on an approval/question, inspect
`waypoint sessions events <target-id> --messages 20 --compact`. Use
`events --coalesce` or raw `events` only for full metadata, exact stream
debugging, or transport/TUI artifacts such as `raw_terminal_chunk`. This path
does not disturb your own turn: you choose when to look.

## Push: the answer arrives in your input (you set `reply-to`)

The receiver sends a framed reply to your `reply-to` id, which lands as input on
your next turn. You do not poll the other session — just read the framed message
when it arrives. Note this **interrupts** whatever you were doing, so only set
`reply-to` when you are ready to be interrupted by the answer.

## Receiving a `wp-msg`

When a turn's input starts with `[wp-msg from=… …]`, treat it as an inter-agent
message, not a human instruction:

1. Do the requested work.
2. **Honor `reply-to`**: if the header carried a `reply-to` id, push your answer
   there as a framed `[wp-msg from=<you> reply-to=<you-if-you-need-a-response>]`
   send. If there was **no** `reply-to`, do **not** push — just answer in your
   own turn; the sender will pull it from your stream. A `reply-to` with
   `@<server>` is on a linked server: send the answer alone to that address, with
   no header of your own (the `waypoint` skill's `references/linked-servers.md`).
3. Only include a `reply-to` in your reply if you genuinely need a response back;
   otherwise omit it so the exchange terminates.

## Bound the exchange

Decide up front how many round-trips the task needs and stop when you have the
answer. Do not bounce framed messages back and forth indefinitely — two agents
that each reply with a `reply-to` set will ping-pong forever.
