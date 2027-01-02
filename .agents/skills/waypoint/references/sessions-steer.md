# Steering Sessions

Send input:

```bash
waypoint sessions send <session-id> <text>
```

A message sent from another session is held, reported as `"send": "held"` with
a `held_message_id`, while the target is in Focus, on a dialog or restoring (a
session without a terminal pane, after a backend restart, reconnect or settings
change). It goes out once the dialog is answered or the restore succeeds; after
a failed restore, once the session is reconnected. While the scheduler is held
(`references/scheduling.md`), no held message goes out on its own; `release`
and `release-all` still deliver.

A send to a `claude_tty` session, or a generic tmux Codex or OpenCode one, exits
1 with a `409` when the message was not, or may not have been, submitted, or
when an earlier send's text is still in the input box. If the error says it was
cleared from the input, send again. Otherwise text may be left in the box: have
the human submit or clear it in the Terminal view, then send again unless the
agent already got this message.

## Shell commands

```bash
waypoint sessions shell <session-id> <command>
```

Runs `<command>` in the session's folder, as `!` does in the agent's own UI,
outside the session's sandbox and approvals. The transcript shows the command and
its output, and the agent's model sees the output. It works on `claude_tty`, Codex
and OpenCode sessions; headless Claude and tmux sessions answer `409`.

The call returns once the agent has accepted the command, not when it ends, and
prints the session; read the output with `sessions events`. A command sent from
another session (`--sender-session-id`, default `$WAYPOINT_SESSION_ID`) goes the
way that session's messages go: the target holds it, reported as `"send": "held"`
with a `held_message_id`, while it is in Focus, on a dialog or restoring, and runs
it once the hold ends. Held commands are listed, released and cancelled with the
held messages below. A command with no sender is the human's and runs at once.

A session that cannot take a command now answers `409` with a reason: a Claude
terminal holding an earlier unsent message (or, with no sender, showing a dialog),
Codex waiting on an approval or compacting. The transcript keeps the command,
marked as not run. A `Command sent: ...` note after a `200` means the agent took
the command but its output may not appear: do not send it again.

A command sent during a turn is handled as the agent does: the Claude terminal
queues it until the turn ends, Codex and OpenCode run it at once beside the turn.
A command that waits for input or runs long keeps running. A command sent to an
idle Codex session stops when the session is interrupted; a Claude terminal's or
OpenCode's command has no stop control. A Claude terminal's command result
carries no exit status.

## Held messages

```bash
waypoint sessions held list <session-id>
waypoint sessions held cancel <held-message-id>
waypoint sessions held release <held-message-id>
```

A held or scheduled message that cannot be submitted is kept here with
`hold_reason: "unsent"` and goes out only on `release`; a later wake also revives
an unsent wake. One without attachments is dropped if the human submits its text
from the input box.
While an earlier send's text is in the box, the other held messages wait, whatever
they were held for, and a `release` of one fails and leaves it as it was.

Cancel your own held message when it has gone stale. Release delivers at once,
overriding Focus, so release only when the human asks. `cancel-all` and
`release-all <session-id>` act on every held message, including other senders'
and scheduled ones.

Attach files to a message with `--attach` (upload-and-send in one step):

```bash
waypoint sessions send <session-id> "here are the files" --attach path/to/a.png --attach path/to/b.txt
```

Pre-upload files and reuse the returned IDs with `--attachment-id` (useful when
the same attachment will be sent to multiple sessions, or when upload and send
happen in separate steps):

```bash
# Upload first — prints {"attachments": [{id, filename, mime, size, kind}, ...]}
waypoint sessions upload <session-id> path/to/a.png path/to/b.txt

# Send later, referencing the IDs
waypoint sessions send <session-id> "here are the files" --attachment-id <id1> --attachment-id <id2>
```

When both `--attach` and `--attachment-id` are present on `sessions send`,
uploaded files come first in the attachment list, followed by the explicit IDs
in the order they were given.

Interrupt only when the user asks, or when a session is clearly stuck and the
user confirms:

```bash
waypoint sessions interrupt <session-id>
```

Terminate only with explicit confirmation:

```bash
waypoint sessions terminate <session-id>
```

After sending input or control signals, re-check state with `waypoint sessions
show <session-id>` or `waypoint sessions events <session-id> --messages N --compact`.
