# Session Lifecycle

## Fork or clone

```bash
waypoint sessions fork <session-id> ["<first message>"] [--title <t>] [--tag k=v]
waypoint sessions fork <session-id> [--from <sequence>|compaction|summary] [--through <sequence>|compaction | --before <sequence>] [--focus "<what to keep>"]
waypoint sessions fork <session-id> --from nothing
waypoint sessions clone <session-id> ["<first message>"] [--title <t>] [--tag k=v]
```

- `fork` starts a new session that continues a copy of the source's
  conversation (the web `/fork`); it needs `supports_fork` in
  `waypoint backends`. Forking a running session copies the conversation up to
  its in-flight message, without the unfinished reply.
- `--from` sets where a fork starts (default the beginning) and `--through` or
  `--before` where it ends (default now). A sequence (`sessions events` shows
  them) means the turn that holds that event; `--before` stops short of it.
  `compaction` is the last compaction, `--from summary` a summary made for the
  fork (with `--focus` where the agent takes one), and `--from nothing` a
  `clone` titled and noted as a fork. A start at a message takes no compaction
  between it and the end, and cannot end `--through compaction`; one after the
  first turn leaves out the model's reasoning. A point the session cannot offer
  is an error and makes no session: a message from before a `/clear`, or, in a
  fork that started at a compaction, from before that compaction, is one. With `--from summary`, a first message
  follows the summary, and is not sent if there is none.
- A fork does not revert files: its folder keeps the changes of the turns it
  leaves out.
- `clone` starts a fresh session with the source's launch settings and no
  conversation (the web `/new`).
- Both are owned by the calling session, so `sessions list --mine` and
  `reap --mine` cover them. The spawner sets ownership only; the permission mode
  comes from the source.
- If the optional first message can't be delivered, the output still carries the
  new session; take its id rather than forking again.

## Revive

```bash
waypoint sessions reattach <session-id>
waypoint sessions resume <session-id>
```

`reattach` revives an `exited` or `error` session with its conversation, without
sending a message (`sessions send` to an exited session also reattaches it); on
a live session it restarts the agent and ends any running turn. `resume` presses
Enter on a live tmux / claude_tty pane. When the Enter submits a message typed
into a Claude composer, the session goes `running` and `sessions wait` tracks
the turn; otherwise the status stays as it was. A generic tmux pane of another
agent keeps its pane-output status. While a dialog is open, `resume` fails
(HTTP 409, exit 1). Answer an approval with `sessions approve` or a plan with
`approve-plan`. A claude_tty session accepts its folder-trust prompt by itself
within a few seconds, so retry then; on a generic tmux pane the human answers
it in the terminal. A generic tmux Codex or OpenCode pane counts as on a dialog
whenever the agent's message box is not up.

## Find exited sessions

`sessions history` searches and pages exited, unpinned sessions, newest
activity first; `QUERY` uses the dashboard search syntax
(`waypoint sessions history --help`):

```bash
waypoint sessions history 'repo:waypoint status:error' --limit 50
waypoint sessions history --cursor <cursor>
```
