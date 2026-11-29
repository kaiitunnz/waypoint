# Steering Sessions

Send input:

```bash
waypoint sessions send <session-id> <text>
```

A message sent from another session is held, reported as `"send": "held"` with
a `held_message_id`, while the target is in Focus, on a dialog or restoring (a
session without a terminal pane, after a backend restart, reconnect or settings
change). It goes out once the dialog is answered or the restore succeeds; after
a failed restore, once the session is reconnected.

A send to a `claude_tty` session succeeds only once the message leaves its input
box. Otherwise `sessions send` exits 1 with a `409`: the message was typed there,
or may be partly typed there, and was not submitted, or an earlier send's text is
still there. When the error says it was cleared from the input, send it again.
Otherwise have the human submit or clear what is there in the Terminal view, and
send again unless they submitted this message. Sends are refused while that text
is there; after a backend restart, only a send of the same text is.

## Held messages

```bash
waypoint sessions held list <session-id>
waypoint sessions held cancel <held-message-id>
waypoint sessions held release <held-message-id>
```

A held or scheduled message that cannot be submitted is kept here with
`hold_reason: "unsent"` and goes out only on `release`. Other held messages wait
while its text is in the input.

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
