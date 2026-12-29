# Update And Deploy

The repository is usually at `$WAYPOINT_HOME`.

## Preferred: `waypointctl update`

```bash
waypointctl update                 # latest release tag
waypointctl update --ref vX.Y.Z    # a specific tag
waypointctl update --nightly       # tip of main
```

`update` refuses to run if the checkout has uncommitted changes, then fetches,
checks out the target (release tags detach; branches like `main` track the
remote tip), and reinstalls `waypointctl` via `uv tool install --reinstall --force`. It does
**not** touch the running stack — apply the new code yourself with
`waypointctl restart` (or `restart backend` / `restart frontend`), getting the
user's permission and following `restart-safety.md` for backend or full-stack
restarts. The restart installs the packages and builds the pages that changed
while the old version keeps serving, then switches.

## Manual flow (when you need step-by-step control)

Before pulling:

```bash
git -C "$WAYPOINT_HOME" status
git -C "$WAYPOINT_HOME" rev-parse --abbrev-ref HEAD
```

If the tree is dirty or not on `main`, stop and tell the user. Otherwise:

```bash
git -C "$WAYPOINT_HOME" pull --ff-only origin main
```

The restart installs changed backend and frontend packages itself. If
`waypointctl/` changed, reinstall from source:

```bash
uv tool install "$WAYPOINT_HOME/waypointctl" --reinstall
```

Then restart only what changed, following `restart-safety.md` for backend or
full-stack restarts.
