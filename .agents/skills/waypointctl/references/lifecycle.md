# Lifecycle Commands

Targets are `backend`, `frontend`, `frontend-preview`, or `all`:

```bash
waypointctl start [backend|frontend|frontend-preview|all]
waypointctl stop [backend|frontend|frontend-preview|all]
waypointctl restart [backend|frontend|frontend-preview|all]
waypointctl status
```

`frontend` covers the optional preview too; `frontend-preview` addresses only the
preview. A service that fails or is late is reported (exit 1) without stopping
the rest. A lone preview start or restart is refused when it would disturb the
running primary; the error names the command to run.

Starting is generally safe. Frontend restart is safe for frontend-only changes.
Backend or full-stack restart requires confirmation because it interrupts live
sessions.

Use `waypointctl restart frontend` after frontend code changes. For backend
changes, follow `restart-safety.md`.

**A restart installs and builds while the old version keeps serving**, then
switches. A code change takes about a minute before the switch, a package update
several minutes. A failed preparation leaves the old version running.

Without `waypointd`, `restart` runs in the foreground until it is done, which
can take minutes: give it a long timeout or run it in the background.

With `waypointd`, `restart` returns as soon as it is taken, while the old
services still read healthy. A refused one (exit 1) was not taken, so there is
nothing to wait for. Otherwise wait for the `operation:` line to go away or to
say `failed`, then read the health:

```bash
for _ in $(seq 1 300); do
  operation=$(waypointctl status | grep '^operation:')
  [[ -z $operation || $operation == *" failed: "* ]] && break
  sleep 2
done
waypointctl status
```

Only one start or restart runs at a time; another is refused with what is
running. A `stop` cancels an operation whose services it touches.

(Do not poll with `waypointctl logs` — it blocks; see `observe.md`.)

**`restart` deploys whatever branch and working tree are checked out** — the
process loads source at startup, so the running stack reflects the on-disk
checkout, not `main`. Running the stack on a feature branch that is behind
`main` silently drops fixes already merged there. Before a backend/full-stack
restart, confirm the checkout is current (e.g. `git rev-list --left-right
--count main...HEAD`); fast-forward or rebase a stale branch onto `main` first.
