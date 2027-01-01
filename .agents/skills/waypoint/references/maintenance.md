# Freeing Database Space

1. Measure with `waypoint maintenance stats`.
2. Dry run `waypoint maintenance clean-history` and `waypoint maintenance
   merge-streamed-events`. Without `--yes` they change nothing. Show the human
   the numbers each prints.
3. Pass `--yes` only on the human's word. Both run beside the server, and a
   stopped run finishes when run again. A refusal that cannot confirm the
   server's version means the server needs a restart first: ask the human.
   `merge-streamed-events` needs the web apps on that version too.
4. The disk gets nothing back until a vacuum, and `clean-history --yes` first
   takes more of it (picture files, the write-ahead log). Where a full disk
   prompted the request, say so before `--yes`.
5. Whatever needs the server stopped is the human's: `waypoint maintenance
   vacuum`, which shrinks the file, `merge-streamed-events --yes
   --server-stopped`, and `rebuild-telemetry`. Stopping the server can cut off
   your own session. Give them the command and, for the vacuum, the free space
   and folders it needs, where `clean-history` printed them.

`trim-events` (deletes history), `prune-orphans` and `clear-structured-logs`
also delete on `--yes`, and dry run without it.
