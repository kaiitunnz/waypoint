# Waypoint

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Waypoint is a personal remote-control companion for Claude Code, Codex, and OpenCode sessions running on your machine. It provides a private, phone-first interface over Tailscale with:

- a unified session list
- chat-style transcript rendering
- raw terminal fallback
- managed launches for new sessions
- tmux attachment for existing sessions
- a usage-telemetry dashboard (tokens, sessions, tool activity, context and provider-limit health)

Waypoint runs on macOS and Linux, and should also work under WSL when the local tooling and network access are available. Some convenience scripts are still OS-specific, for example the backend LaunchAgent helper is macOS-only.

## Issues

Use GitHub Issues directly for active bugs and feature requests.

- one leaf issue per actionable bug or feature request
- lowercase title prefixes: `bug: ...` and `feat: ...`
- label bug reports with `bug` and feature requests with `enhancement`

## Layout

- `backend/` — FastAPI daemon, tmux/session runtime, auth, persistence
- `backend/src/waypoint/backends/` — one package per coding agent (`claude_code/`, `codex/`, `opencode/`) plus the transport packages (`claude_tty/` for the tty-tail Emulated transport, `tmux/` for the raw Terminal transport); see [`docs/coding_agent_plugins.md`](docs/coding_agent_plugins.md) for the plugin contract and extension recipe
- `waypointctl/` — standalone control-plane package and daemon (`uv tool install ./waypointctl`, `pipx install ./waypointctl`)
- `frontend/` — Next.js PWA client (v1)
- `frontend-v2/` — the v2 client, served instead of or beside v1 (see [Local stack supervisor](#local-stack-supervisor))
- `packages/web-core/` — `@waypoint/web-core`, the TypeScript source package the frontends share

A single long-lived **personal assistant** thread — which answers host questions, grounds itself in your running sessions, and manages them via the `waypoint sessions` CLI — can be enabled in `waypoint.yaml`. Its coding backend, model, and permission mode are switchable on the fly, and the thread can be terminated, reattached, or context-cleared from the assistant page; see [`docs/personal_assistant.md`](docs/personal_assistant.md).

The **Telemetry** page turns your session/token/context/rate-limit signals into a local-first, privacy-preserving usage history — token consumption, session and turn activity, tool outcomes, context pressure, and provider limits, with drill-downs and evidence-linked insights (and an optional AI summarizer). Collection is aggregate-only and stays on the host; see [`docs/telemetry.md`](docs/telemetry.md).

## Supported agent versions

Waypoint speaks to Claude Code, Codex, and OpenCode through wire formats that change between releases (stream-json envelopes, codex app-server RPCs, hook-event shapes, REST/SSE event streams). Bumps outside the tested range are likely to work but are not guaranteed.

| Agent       | Tested versions   | Wire entry point                                                     | Notes                                                                                       |
| ----------- | ----------------- | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| Claude Code | `2.1.178` | `claude -p --input-format=stream-json --output-format=stream-json --permission-prompt-tool stdio` | Approvals ride the `can_use_tool` control protocol; `CLAUDE_CODE_WORKFLOWS=1` enables the Workflow tool. Also relies on `--include-hook-events`, the `system/status`/`compact_boundary` events, and `--session-id`/`--resume`. The turn-boundary shapes are from `2.1.332`. |
| Codex CLI   | `0.180.0` | `codex app-server --listen stdio://`                                 | Driven via the `openai-codex` Python SDK (`thread_*` / `turn_*` RPCs). Managed local sessions run the bundled `openai-codex-cli-bin` binary of the SDK's version. |
| Codex SDK   | `0.180.0` | `openai-codex` on PyPI                                              | Pinned in `backend/pyproject.toml`. |
| OpenCode   | `2.4.1`        | `opencode serve` with the 2.x server API (REST + SSE)            | Requires OpenCode 2.x; discovers models from `/api/model`. |

To extend this matrix:

1. Update the row above with the new tested version.
2. Re-run the integration paths that touch the wire format:
   - Claude: `backend/src/waypoint/backends/claude_code/normalize.py` (status / compact / rate-limit / approval / content-block helpers) and `adapter.py`'s `_handle_*` stream handlers, plus `_handle_can_use_tool` for tool approval over the control protocol; the turn-boundary shapes (stream-json `result.terminal_reason`, `result.stopped_by_permission_check`, `compact_metadata.trigger` and `parent_tool_use_id`; the transcript's `message.stop_reason`, `origin.kind`, `promptSource`, `queueTranscriptOnly`, `toolUseResult`, `toolDenialBeforeRun`, `compactMetadata.trigger` and `local_command` records; and the interrupt markers) in `turn_boundaries.py`, `adapter.py` and `claude_tty/normalize.py`; remote launch in `backends/claude_code/remote.py::_build_remote_claude_command`.
   - Codex: `backend/src/waypoint/backends/codex/normalize.py::map_notification` and the SDK calls in `backends/codex/adapter.py::CodexAppServerAdapter`.
   - OpenCode: the event and history converters in `backend/src/waypoint/backends/opencode/normalize.py` and the HTTP/SSE adapter in `backends/opencode/adapter.py::OpenCodeAdapter`.
3. If a bump breaks an event shape, prefer adding a branch in the relevant `normalize.py` over hard-pinning.

Adding a brand-new coding agent (Aider, …) is its own flow — the runtime, API, and frontend dispatch by plugin id, so a new agent is "implement an agent plugin that satisfies the [`BackendPlugin`](backend/src/waypoint/backends/base.py) protocol, declare its supported transports, and register it." See [`docs/coding_agent_plugins.md`](docs/coding_agent_plugins.md) for the contract, capability descriptor, and a step-by-step recipe.

## Install

### Bootstrap installer

```bash
curl -fsSL https://raw.githubusercontent.com/kaiitunnz/waypoint/main/scripts/install.sh | bash
```

The installer fetches the latest tagged release, clones the repo to `~/.waypoint/app` (or `$WAYPOINT_HOME` if set — use a dedicated directory, not an existing development clone), seeds default config files with a random password, and installs `waypointctl`. It does not start the stack — run `waypointctl start` (or `waypointctl start backend`) yourself once it finishes. To pin a specific version, pass `--ref` through the pipe:

```bash
curl -fsSL https://raw.githubusercontent.com/kaiitunnz/waypoint/main/scripts/install.sh | bash -s -- --ref v0.1.0
```

or set `WAYPOINT_VERSION=v0.1.0` in the environment before running. To track the bleeding edge instead of a release, pass `--nightly` (the tip of `main`). Prerequisites: git and Node.js ≥ 20 (npm included); `uv` is installed automatically if absent.

Bring the stack up with `waypointctl start`. Use `waypointctl update` to upgrade to the latest release, `waypointctl update --ref vX.Y.Z` to pin a specific version, or `waypointctl update --nightly` to track `main`; `update` leaves the stack untouched, so run `waypointctl restart` afterward to apply the new code. Add `--check` to any of these to report whether an update is available without applying it (handy on a schedule).

To remove Waypoint, run `waypointctl uninstall` (add `--purge` to also delete the state and data directories). It stops the stack, strips the `WAYPOINT_HOME` shell-profile entry, removes the managed checkout, and uninstalls `waypointctl`; `curl`-based installs can instead run `scripts/uninstall.sh` directly.

**OpenCode** — the `opencode` CLI, version 2.x, must be installed separately and present on your PATH; Waypoint does not bundle it. A 1.x server is refused with an upgrade message. OpenCode 2.x migrates a 1.x history when it first runs, and sessions keep their ids.

### Install from source / development

#### Backend

```bash
cd backend
cp waypoint.example.yaml waypoint.yaml
# edit waypoint.yaml and set a real password
uv sync --group dev
uv run pre-commit install
uv run waypoint serve
```

Waypoint uses the `openai-codex` Python SDK (pulled from PyPI) for managed Codex app-server sessions; the matching Codex binary ships with it via `openai-codex-cli-bin`.

For a full backend quality pass before committing, run:

```bash
cd backend
uv run pre-commit run --all-files
```

To install the backend as a macOS LaunchAgent:

```bash
cd backend
./scripts/install_launchd.sh
```

Backend config precedence:

- CLI flags such as `waypoint --config ... serve --host ... --port ...` (`--config` is a top-level option, before the command)
- `WAYPOINT_*` environment variables (set in your shell, systemd unit, or LaunchAgent)
- values from `backend/waypoint.yaml`
- built-in defaults

The YAML file is the canonical place for settings; env vars are an escape hatch for machine-specific overrides. See `backend/waypoint.example.yaml` for the full schema, including optional named `ssh_targets` that add remote coding backends to the frontend picker.

The frontend launch form also reads `default_backend` and `default_cwd` from backend config through `/api/me`, so switching to a different Waypoint backend updates those defaults automatically. If the selected Waypoint host exposes SSH targets, those appear in the same picker and only affect new managed launches on that host.

`waypoint sessions start --cwd <repo> --worktree <branch>` starts a session in a new git worktree on a new branch, which the Waypoint server makes on its own machine. The worktree goes beside the repository, as `<repo>-<branch>` with the branch's slashes turned into dashes. Set `worktree_dir` (or `WAYPOINT_WORKTREE_DIR`) to an absolute folder to make them there; the folder is created if it is missing. Deleting the session removes the worktree, and its branch once merged. An SSH target needs a repository and a worktree folder that it shares with the server at the same paths.

When an SSH target is selected, the launch form uses that target's `default_cwd` as the default remote path and lets you override it per launch, suggesting directories on the target as you type. Managed sessions now use the same `cwd` value for UI display and the actual SSH-side working directory.

Remote sessions have the same workspace explorer, file finder, git changes, path completion, and skill completion as local sessions. They run over SSH, one command per operation, and require `python3` and `git` on the target. `ControlMaster`/`ControlPath`/`ControlPersist` in `ssh_args` (see the example config) reuse one connection across operations.

#### Frontend

The frontends and `packages/web-core` form one npm workspace with a single install and lockfile at the repo root:

```bash
npm install            # from the repo root, installs every workspace
cd frontend            # or frontend-v2
npm run dev
```

Frontend dev notes:

- `npm run lint && npm run build` run per app; `cd packages/web-core && npm run typecheck && npm test` cover the shared package.
- `npm run dev` binds to `0.0.0.0` so the phone can reach the dev server over Tailscale.
- The dev config auto-allows the machine's non-internal IPv4 addresses, including typical Tailscale `100.x.x.x` addresses, and emits both bare hosts and full `http://host:3000` origins.
- If you still need extra origins, set `NEXT_ALLOWED_DEV_ORIGINS` (comma-separated) in your shell or in a `.env.local` you create yourself in the app directory (`frontend/` or `frontend-v2/`).
- For the most reliable phone check-in flow, prefer `npm run build && npm run start` over `npm run dev`.

The frontend stores each backend's base URL and bearer token in local storage.

When the frontend is opened from a phone, it now infers the backend URL from the current page host and port `8787`. Example:

- frontend: `http://100.x.y.z:3000`
- inferred backend: `http://100.x.y.z:8787`

The v2 app keeps a sign-in for each of several servers: add one from the server switcher, and move between them without their passwords. Edit changes a saved server's name or address. An address where another server answers is refused. No password is asked where the same server answers there and takes the saved sign-in; to tell, `/health` gives each server's random id without a sign-in.

#### HTTPS over Tailscale

The app works over plain HTTP. To serve it over HTTPS, enable MagicDNS and HTTPS certificates for your tailnet, then run on the machine that runs Waypoint:

```bash
tailscale serve --bg --https=3000 http://127.0.0.1:3000   # the app
tailscale serve --bg --https=8787 http://127.0.0.1:8787   # the server: API, sockets, files and terminal
```

Open the app at `https://<machine>.<tailnet>.ts.net:3000`. It calls its server at the same name on port 8787, so keep that port number. `tailscale serve reset` removes both, along with anything else the machine serves.

Most browsers block an HTTPS page from calling a plain-HTTP server on another machine, so every server the app is to reach from there needs HTTPS too: run the second command on each, and add it by its full `ts.net` name. A page on HTTP reaches servers over either.

The server accepts pages on `ts.net` names, Tailscale addresses and short host names. For a page served from any other origin, set `cors_origins` or `cors_allow_origin_regex` in `waypoint.yaml` (or `WAYPOINT_CORS_ORIGINS` / `WAYPOINT_CORS_ORIGIN_REGEX`).

### Multiple tailnets per host

If one host must participate in more than one tailnet, run one Docker-backed Tailscale profile per tailnet. Each profile is a separate container and a separate Tailscale node.

See [waypointctl/README.md](waypointctl/README.md) for the command syntax, configuration variables, and startup checks.

## What agent sessions inherit

A session gets the backend's environment without Waypoint's own secrets: `WAYPOINT_PASSWORD`, `WAYPOINT_TOKEN`, `WAYPOINT_TELEGRAM_BOT_TOKEN`, `LUMID_TOKENS`, `TS_AUTHKEY`, and every variable a `bot_token_env` or `token_env` in `waypoint.yaml` names. The backend takes them out of its environment at startup. `waypoint serve` gives sessions `WAYPOINT_DATA_DIR`, and `WAYPOINT_CONFIG_PATH` where it has a config file, so the `waypoint` CLI in a session signs in with the token file in the server's data dir. Unset both before running a separate server from a session, or it uses this server's data dir.

A session's own launch environment can still set any of these. A tmux pane that was already running keeps the variables it was started with until it is relaunched. This stops inheritance only: an agent runs as the same user, so it can still read `.env`, `waypoint.yaml`, the token file and the backend's initial environment.

## Linked servers

Link two Waypoint servers in the app (Settings → Linked servers) and the agents on one can list the other's sessions, read their conversations, send them messages and reopen ended ones. Reading and reopening can each be switched off. A link can do nothing else: no starting new sessions, no ending or configuring them, no approvals, shell commands or files.

A link does not protect against agents that run as your user: they can read the key their server stores, and a message from a linked server is input to your agent. Over http both cross the network in the clear. See [`docs/links.md`](docs/links.md).

## Local stack supervisor

`waypointctl` is the canonical way to run the local stack. It's an installable
Python control plane that supervises backend + frontend without depending on
the legacy shell script. Install it once:

```bash
uv tool install ./waypointctl
# or: pipx install ./waypointctl
```

Then from the repo root (or anywhere, with `--home <repo>`):

```bash
waypointctl start                   # bring up backend + frontend, exits when ready
waypointctl status                  # pid, port, health for each service
waypointctl logs                    # tail backend + frontend logs
waypointctl restart [backend|frontend|frontend-preview|all]
waypointctl stop
waypointctl daemon start            # opt in to the long-lived waypointd supervisor
```

What it does:

- installs the backend's and the frontends' packages and builds the pages, where needed, before it stops or starts anything
- starts `uv run waypoint serve` in `backend/` (in its own process group)
- runs `npm run start` for the selected frontend app (`frontend/` or `frontend-v2/`) and the preview app when configured
- waits for backend `http://127.0.0.1:8787/health` and each frontend's root URL
  before reporting success
- stores PID files, logs, and default backend/uv-cache directories under
  `WAYPOINTCTL_STATE_DIR` (defaults to `~/.waypoint/`)

Configuration comes from a repo-root `.env` file if present:

```bash
cp .env.example .env
```

Useful overrides (set in `.env` or per invocation):

```bash
WAYPOINT_STACK_BACKEND_PORT=8788 WAYPOINT_STACK_FRONTEND_PORT=3001 waypointctl start
WAYPOINT_STACK_CONFIG=/absolute/path/to/waypoint.yaml waypointctl restart
WAYPOINT_STACK_BACKEND_DATA_DIR=/tmp/waypoint-data waypointctl start
```

To start the backend with automatic delivery held, for example on a database restored from a backup, write a file named `hold-scheduler-on-next-start` into its data directory before the start; `waypoint schedule resume` ends the hold. See [Holding automatic delivery](.agents/skills/waypoint/references/scheduling.md#holding-automatic-delivery).

`WAYPOINT_STACK_FRONTEND=v2` serves the v2 app (`frontend-v2/`) on the frontend port; the default is `v1`. Set `WAYPOINT_STACK_FRONTEND_PREVIEW_PORT` to also run the other app on that port as a `frontend-preview` service. See [`waypointctl/README.md`](waypointctl/README.md).

By default each command runs in-process and exits when the work is done.
`waypointctl daemon start` brings up a long-lived `waypointd` that subsequent
commands transparently route through; this is useful when an agent hosted by
Waypoint itself needs to issue `restart` without taking its own process tree
down. See [`waypointctl/README.md`](waypointctl/README.md) for the daemon
model, agent-restart safety check, and full env-var reference.

For a machine-managed background backend on macOS, `backend/scripts/install_launchd.sh`
remains the right tool; treat the frontend separately.

### Legacy: `scripts/waypoint.sh`

The shell-based supervisor is preserved for users on the existing workflow
and will be **deprecated** once we're confident `waypointctl` covers all
their cases. It writes state under `tmp/waypoint/` (repo-local) and the two
tools do not share state by default. New work should target `waypointctl`.

```bash
./scripts/waypoint.sh start | stop | restart | status | logs
```

## Database maintenance

The server stores a finished streamed item (a Codex reply, reasoning or command output) as one event, and merges the open items of a session when it exits. `waypoint maintenance merge-streamed-events` does the same for stored history, including items a restart or a crash cut off. It is a dry run without `--yes`, and running it again finishes a stopped run. It runs beside the server, which must be on a version that merges items, as must the web apps.

To keep the server's writes from waiting, a transaction starts no further item once it has held the database's write lock for about two seconds, and an item that handles more than 64 MiB or replaces more than 200,000 events is deferred: the command reports it, in a dry run too. These limits apply unless `--server-stopped` is given, since the command sees only a server at the configured address, not one elsewhere on the same database. With the server stopped, `--yes --server-stopped` merges the deferred items; it needs nothing answering at the configured address and no other connection open on the database.

`waypoint maintenance clean-history` frees the space older history takes, and conversations stay whole. It removes each Codex turn's superseded diff notes (one that holds changes the later ones lack stays) and moves the pictures that tool results hold in the database into attachment files. It is a dry run without `--yes`, and running it again finishes a stopped run. It runs beside the server, which must be on this version. A turn that may still run is left alone, and so is an event whose picture is too large, unreadable or not writable.

The database file shrinks after `waypoint maintenance vacuum`, run with the server stopped. A vacuum needs free space both beside the database and in SQLite's temporary folder, up to twice the cleaned database's size in each; `clean-history` says how much and where.
