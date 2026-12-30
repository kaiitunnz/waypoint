# waypointctl

`waypointctl` is the standalone Waypoint control plane. It supervises the
backend and frontend services without depending on `scripts/waypoint.sh`.

## Install

```
uv tool install ./waypointctl
# or
pipx install ./waypointctl
```

This installs one console script: `waypointctl`. The optional daemon
(`waypointd`) is launched by `waypointctl daemon start` and runs as
`python -m waypointctl.daemon` under the hood.

## Commands

```
waypointctl --home <repo> start [backend|frontend|frontend-preview|all]
waypointctl --home <repo> stop  [backend|frontend|frontend-preview|all]
waypointctl --home <repo> restart [backend|frontend|frontend-preview|all]
waypointctl --home <repo> status
waypointctl --home <repo> logs  [backend|frontend|frontend-preview|all]
waypointctl daemon start | stop | restart | status
waypointctl doctor
```

`--home` (or `WAYPOINT_HOME`) points at the Waypoint repository root.
If unset, waypointctl walks up from the current directory looking for
`backend/`, `frontend/`, and `scripts/`.

## Start and restart

`start` and `restart` install and build what changed **while the running
services keep serving**. A restart then switches over, and is down for about as
long as the services take to start.

- Only what the target needs is prepared: the backend's packages (`uv sync`),
  the frontends' packages (`npm ci`) and each app's build. With nothing changed,
  nothing is installed or built.
- Preparation uses `.waypoint-stage-*/` in the checkout and
  `backend/.venv-next-*/`. A package update needs disk room for a second
  `node_modules` and backend environment while it runs. Replaced folders are
  deleted in the background once the services are up. One that a failed switch
  cannot put back stays in a `*-kept` folder, named in the error, until you
  delete it.
- A rebuilt backend environment holds the locked packages only. A linked one is
  replaced where the link points. A mount point, a folder that is not a virtual
  environment, or one in a folder that cannot be written is left to `uv run`,
  which syncs it as the backend starts, within the health deadline.
- A failed preparation is reported and exits 1. `restart` then changes nothing
  and the running version stays up; `restart backend` deploys the backend alone
  when only a page does not build. `start` starts whatever it could prepare.
- A checkout that changes while it is being prepared is prepared again.
- A service that is late or fails to start is reported (exit 1) and the others
  stay up. A late one is left starting.

One start or restart runs at a time per state directory; a second is refused
with a message saying what is running. `stop` is always taken. A stop that
touches a service of the running operation cancels the whole operation: what you
asked to stop is stopped, and the operation changes nothing further. A `start`
or `restart` still waiting for a cancelled one to end is cancelled by any stop.

`status` shows what is running after the service lines, such as
`operation: restart all: building frontend`, and why the last start or restart
failed (`operation: restart all failed: ...`) until the next one or a full
`stop`.

## State directory

State (PID files, logs, default data dirs) lives under
`WAYPOINTCTL_STATE_DIR`, defaulting to `~/.waypoint/`:

```
~/.waypoint/
├── run/           waypointd.{sock,pid,identity}, {backend,frontend,frontend-preview,caffeinate}.{pid,identity}, {frontend,frontend-preview}.variant, operation.{lock,json,cancel}, services.lock
├── logs/          waypointd.log, backend.log, frontend.log, frontend-preview.log
├── tailscale/     Docker-backed tailnet state (per-profile dirs + `active-profile` marker)
├── backend-data/  (default; overridable via WAYPOINT_STACK_BACKEND_DATA_DIR)
└── uv-cache/      (default; overridable via WAYPOINT_STACK_UV_CACHE_DIR)
```

This is intentionally separate from `scripts/waypoint.sh`'s
repo-local `tmp/waypoint/`. The two tools do not share state by default;
point one at the other's directory with the env vars below if you want
them to.

Each `.identity` file identifies the process its `.pid` file was written for. If
another process has taken that process id, as after a crash or a reboot, the
service (or `waypointd`) reads as stopped and that process is not signalled. A
`.pid` file without an `.identity` file is trusted.

## Environment overrides

All `WAYPOINT_STACK_*` knobs honored by the shell script are honored here
too. `.env` at the repo root is loaded via `python-dotenv` and merged
*over* the process environment, matching `set -a; source .env`. Shell
features like `$VAR` interpolation and `$(...)` substitution in `.env`
are not supported.

| Variable | Default | Effect |
| --- | --- | --- |
| `WAYPOINTCTL_STATE_DIR` | `~/.waypoint` | Root of the state tree. |
| `WAYPOINTCTL_DAEMON` | unset | When `1`, route every command through `waypointd` (auto-starting it if needed). |
| `WAYPOINT_STACK_BACKEND_HOST` | `0.0.0.0` | Backend bind host. |
| `WAYPOINT_STACK_BACKEND_PORT` | `8787` | Backend port. Also forwarded to the frontend build as `NEXT_PUBLIC_BACKEND_PORT` so the picker infers the right URL; the cached build is invalidated when this changes. |
| `WAYPOINT_STACK_CONFIG` | `backend/waypoint.yaml` | Path to backend config (relative paths resolve under `--home`). |
| `WAYPOINT_STACK_BACKEND_DATA_DIR` | `<state-dir>/backend-data` | Backend data directory. |
| `WAYPOINT_STACK_FRONTEND_HOST` | `0.0.0.0` | Bind host for both frontends. Health checks probe `127.0.0.1`, so use `0.0.0.0` or `127.0.0.1`. On Linux, the `waypointctl tailscale` sidecar cannot reach a frontend bound to `127.0.0.1`. |
| `WAYPOINT_STACK_FRONTEND_PORT` | `3000` | Frontend port. |
| `WAYPOINT_STACK_FRONTEND` | `v1` | App served on the frontend port: `v1` (`frontend/`) or `v2` (`frontend-v2/`). |
| `WAYPOINT_STACK_FRONTEND_PREVIEW_PORT` | unset | Also serve the other app on this port as the `frontend-preview` service. Must differ from the backend and frontend ports. `waypointctl tailscale up` exposes it beside them. |
| `WAYPOINT_STACK_FRONTEND_DEV` | `0` | When `1`, start the frontend app(s) in `npm run dev` mode. |
| `WAYPOINT_STACK_START_TIMEOUT` | `30` | Seconds to wait for each started service's health probe. |
| `WAYPOINT_STACK_UV_CACHE_DIR` | `<state-dir>/uv-cache` | Backend `UV_CACHE_DIR`. |
| `WAYPOINT_STACK_FORCE_FRONTEND_BUILD` | `0` | When `1`, always rebuild the frontend app(s) before `npm run start`. |
| `WAYPOINT_STACK_CAFFEINATE` | `1` | macOS only: hold a `caffeinate -i -s` for the lifetime of the stack. |
| `WAYPOINT_STACK_CONTROL_HOST` | `0.0.0.0` | Bind host for the daemon's remote-control console. |
| `WAYPOINT_STACK_CONTROL_PORT` | `8799` | Port for the daemon's remote-control console; `0` disables it. |

## Frontend variants

The repo root is an npm workspace holding the v1 app (`frontend/`), the v2 app
(`frontend-v2/`) and the shared `packages/web-core/`. Dependencies install once,
at the root, with `npm ci`.

`WAYPOINT_STACK_FRONTEND` chooses the app behind `WAYPOINT_STACK_FRONTEND_PORT`
(service `frontend`). With `WAYPOINT_STACK_FRONTEND_PREVIEW_PORT` set, the other
app runs beside it as `frontend-preview`, with its own pid, log, and health
check. `status` shows which app each service is running (`variant=v1|v2`).

- `start`, `stop`, `restart`, and `logs` on `frontend` cover both services;
  `frontend-preview` targets only the preview, and `all` includes it.
- Each app keeps its own build cache under its `.next/`, reused until its inputs
  or `WAYPOINT_STACK_BACKEND_PORT` change.
- Both apps share one `node_modules`, so a command that would reinstall
  dependencies under a running frontend is refused; use `restart frontend`.

## Multiple tailnets per host

`waypointctl tailscale` manages Docker-backed Tailscale profiles for hosts that must participate in multiple tailnets. Each profile maps to one container and one tailnet node:

```
waypointctl tailscale up <profile>
waypointctl tailscale down <profile>
waypointctl tailscale status <profile>
waypointctl tailscale logs <profile>
```

Copy the repo-root [`.env.example`](../.env.example) to `.env`, then set:

- `TS_AUTHKEY` for `tailscale up`
- `TS_HOSTNAME` to override the node name
- `TS_IMAGE` to override the container image
- `TS_HOST_ALIAS` to override the in-container alias for the host (defaults to `host.docker.internal`; change it on hosts where `--add-host …:host-gateway` resolves differently)

The helper reads the same repo-root `.env` that the rest of `waypointctl` loads.
Each profile keeps its Docker/Tailscale state under `~/.waypoint/tailscale/<profile>/`.

Each verb runs a preflight that checks whether Docker and Tailscale are installed locally:

- Docker installed: the verb runs. `up` additionally prompts for interactive confirmation when Tailscale is also installed, so you opt in to the Docker path rather than reaching for the host-level `tailscale` binary.
- Docker missing, command is `status`: degrade gracefully — print `docker not installed; no tailscale container on this host.` and exit 0. `status` is a read-only query and should not error on hosts that have never used the helper.
- Docker missing, command is `up`/`down`/`logs`: abort with a message identifying what's wrong. `logs` uses a verb-specific message; `up`/`down` say either "Docker is missing" (if Tailscale is present) or "install either Docker or Tailscale" (if neither is).

## Daemon mode

By default `waypointctl` runs in-process: it spawns/manages the backend
and frontend itself, then exits. **`waypointd` is off and never
auto-spawns.** Start it explicitly when you want a long-lived
supervisor:

```
waypointctl daemon start
waypointctl daemon status
waypointctl daemon stop
```

Once `waypointd` is running, subsequent `waypointctl` commands route
through it transparently. Set `WAYPOINTCTL_DAEMON=1` to make every
command go through the daemon and auto-start it on first invocation.

### Why use the daemon

`waypointctl restart backend` issued from inside the backend's own
process tree (e.g., an agent session that Waypoint itself is hosting)
would kill the caller mid-restart in in-process mode. The CLI detects
this case and refuses with a pointer to `waypointctl daemon start`.

When `waypointd` is running, `restart` and `stop` are **deferred**:
the daemon acknowledges the request, closes its end of the socket,
and only then does the work on a worker thread. The caller gets
its exit code before the backend (and any process descended from it)
is signalled, so a Waypoint-hosted agent can issue a restart and have
its `subprocess.run` return cleanly before its own process tree is
torn down.

Side effect of deferral: deferred commands don't stream progress logs
to the client. `restart`/`stop` reply `ok` as soon as they are taken (a
restart during another operation is refused instead); the work is visible
in the daemon's own log (`<state-dir>/logs/waypointd.log`), and its
progress or failure in `waypointctl status`. `start` and `status` stay
synchronous and stream output.

`waypointd` reads its configuration (including `.env` and the variables above)
once, when it starts; run `waypointctl daemon restart` after changing it.

Pass `-w` / `--wait` to `stop` or `restart` to force the daemon to run
the command synchronously and stream its progress, the same way `start`
behaves. When `--wait` is set, the agent-restart safety check applies
even in daemon mode — the CLI can't be inside the target's process tree
because it stays on the wire across the kill.

`waypointctl daemon stop` stops only the daemon; backend and frontend were
spawned in their own sessions and keep running, so it doesn't bounce the
stack (the CLI hints at `waypointctl stop` if you meant to bring those down
too). A preparation in progress is cancelled, leaving the running services as
they are. It waits for the daemon to fully exit before returning — graceful
shutdown can take up to 30s while in-flight workers drain — so that
`daemon stop && daemon start` reliably replaces the daemon instead of racing
a half-exited one; pass `--no-wait` to skip the wait. To roll the daemon
onto new code, use `waypointctl daemon restart`.

### From inside an agent session

The daemon is handed none of a session's variables (`WAYPOINT_SESSION_ID`,
`CLAUDECODE`, `TMUX`, `VIRTUAL_ENV` and the like). `daemon restart` run inside a
session asks the running daemon to re-execute itself: it starts again from the
environment it was first started with, reads `.env` afresh and loads the
installed code. The services keep running, as with any daemon restart. A daemon
restarted this way takes no variable exported in the session: set it in `.env`,
or restart from a shell outside a session.

`daemon start` inside a session, and `daemon restart` there with no daemon that
can re-execute itself, start the daemon from the session's environment minus
those variables. Other variables the session set, such as an account profile's
config directory, stay. Without a daemon, `start` and `restart`
start the services from the calling shell's environment, session variables
included.

A session does not inherit the password, the bot and provider tokens or the
Tailscale key ([what agent sessions inherit](../README.md#what-agent-sessions-inherit)).
Keep tokens in `.env`, and the password there or in `waypoint.yaml`: a start from
inside a session that would begin a backend is refused without one.

### Out-of-band remote control

While the daemon runs it also serves an HTTP control console on
`WAYPOINT_STACK_CONTROL_PORT` (default `8799`, exposed over Tailscale beside
the backend and frontend ports). It lives in the supervisor rather than a
managed service, so it stays reachable when a corrupt frontend build or a
crashed backend has made the normal app unloadable — the break-glass path
for when the only thing to hand is a phone. It drives the same stack/process
layer `waypointctl` does and never touches the app's session data.

Open `http://<host>:8799/`, authenticate with `WAYPOINT_PASSWORD`, and you
get:

- **Status** — health, pid, port, and app variant for backend, frontend, and
  the preview when configured, so you can watch a restart come back up.
- **Logs** — the tail of `backend.log` / `frontend.log` / `frontend-preview.log`,
  to see why a build broke before acting.
- **Lifecycle** — `restart` / `stop` / `start` a service or the whole stack,
  the same as `waypointctl <action> <target>`.
- **Redeploy** — restart the whole stack on one of three channels:
  - **stable** — check out the latest release tag, then restart.
  - **nightly** — check out the tip of `main`, then restart.
  - **current** — restart the checked-out tree with no git update; the only
    channel that works on a dirty or unmanaged checkout. Stable and nightly
    fail safe there, surfacing git's refusal and leaving the stack untouched.

It refuses to run unless a real `WAYPOINT_PASSWORD` is set, locking out after
repeated failed logins, so it can't become an open control surface on the
tailnet. It can only do what `waypointctl` itself can — a fixed set of
actions, no arbitrary commands — and logs each one.

The console exists only while `waypointd` runs. Expose it over Tailscale
only, never publicly; set `WAYPOINT_STACK_CONTROL_PORT=0` to disable it; and
run `waypointctl doctor` to print its URL and confirm it responds.

#### API

The page is backed by a token-authenticated JSON API, so an agent can drive
it with `curl`: `POST /api/login` with the password for a bearer token, then
pass it as `Authorization: Bearer <token>` on the rest.

| Method · path | Auth | Body / query → result |
| --- | --- | --- |
| `GET /` | — | The console page. |
| `GET /health` | — | Liveness of the control plane itself. |
| `POST /api/login` | password | `{password}` → `{token, expires_in}`. |
| `GET /api/status` | token | → service status, in-flight/last `ops` per target, and `operation`. |
| `GET /api/logs?target=&n=` | token | `target` = `backend`\|`frontend`\|`frontend-preview`, `n` lines → `{lines}`. |
| `POST /api/action` | token | `{action: start\|stop\|restart, target: backend\|frontend\|frontend-preview\|all}` → `202`; async. |
| `POST /api/redeploy` | token | `{channel: stable\|nightly\|current}` → `202`; async. |

```bash
host=http://<host>:8799
token=$(curl -s "$host/api/login" -d '{"password":"…"}' | jq -r .token)
curl -s "$host/api/status" -H "Authorization: Bearer $token"
curl -s "$host/api/action" -H "Authorization: Bearer $token" \
  -d '{"action":"restart","target":"frontend"}'
```

Mutating calls return `202` and run in the background; poll `GET /api/status`
and read the matching entry in `ops` for the outcome. A `stop` sent while its
target has a running entry is listed as `stop-<target>`. `operation` is
`{action, target, phase, error, ended}` for the running start or restart,
however it was asked for, or else for the last one; `error` says why one failed.
It is null before the first, after a full `stop`, and when one never finished. A start, restart or redeploy during another gets `409` with what is
running; `stop` is always accepted.

## Logs

`waypointctl logs` execs `tail -n 50 -f` against the log files in
`<state-dir>/logs/`. This is the only place waypointctl shells out to a
system tool for stack control.
