# Showing files to the human

## In the chat: `sessions post-files`

Use it when the human should see a file where you are talking to them: a
screenshot, a chart, a report.

```bash
waypoint sessions post-files shot.png report.pdf --caption "After the fix"
```

The files appear in your own conversation at that point, pictures as pictures.
It takes no session id and sends no agent a message. One command is one entry,
so name every file in it (at most 20, each within the upload limit; a caption of
at most 2000 characters). Posted files stay as long as the session does.

## In the Files panel only: `sessions upload`

```bash
waypoint sessions upload <session-id> <file> [<file> ...]
```

For files that need no place in a conversation, or that belong in another
session's Files panel. `$WAYPOINT_SESSION_ID` is your own id (the shell of an
OpenCode chat session has none; use `post-files` there). An upload nothing keeps
is swept once older than `WAYPOINT_ATTACHMENT_ORPHAN_TTL_SECONDS` (default
**24h**): pass `--pin` to keep it.

A file in a session's working directory needs neither: the human can open that
session's file explorer. A file anywhere else is invisible until you post or
upload it. Everything here goes when the session is **deleted or reaped**, so
commit what must outlive it.

## Managing what's there

```bash
waypoint sessions attachments list <session-id>
waypoint sessions attachments get <session-id> <att-id>      # download one back
waypoint sessions attachments pin <session-id> <att-id>      # unpin re-exposes it to the sweep
waypoint sessions attachments delete <session-id> <att-id>   # delete-all clears the session
```

## Notes

- Each file is capped by `WAYPOINT_MAX_UPLOAD_BYTES` (default 25 MiB); a larger
  one is refused with `413`.
- To hand a file to an **agent** with a message, use `sessions send --attach
  <file>` (or `--attachment-id <id>`).
