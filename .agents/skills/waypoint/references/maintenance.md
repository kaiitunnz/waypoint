# Freeing Database Space

For a large database, or a human who asks to free space.

1. Measure with `waypoint maintenance stats`.
2. Dry run `waypoint maintenance clean-history` and `waypoint maintenance
   merge-streamed-events`. Without `--yes` they change nothing. Show the human
   the numbers each prints, the picture files added included.
3. Pass `--yes` only on the human's word. Both run beside the server, and a
   stopped run finishes when run again. A refusal that cannot confirm the
   server's version means the server needs a restart first: ask the human.
4. The file on disk shrinks only by `waypoint maintenance vacuum`, with the
   server stopped. From inside a Waypoint session, leave that to the human, as
   stopping the server can cut off your own session: give them the command, and
   the free space and folders the output names.
