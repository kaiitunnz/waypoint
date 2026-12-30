# Environment And State

Common environment variables:

- `WAYPOINT_HOME`: repo root used by `waypointctl --home`.
- `WAYPOINTCTL_DAEMON=1`: route commands through `waypointd`.
- `WAYPOINT_STACK_BACKEND_PORT`: backend port override.
- `WAYPOINT_STACK_FRONTEND_HOST`: bind host of both frontends; default `0.0.0.0`.
- `WAYPOINT_STACK_FRONTEND_PORT`: frontend port override.
- `WAYPOINT_STACK_FRONTEND`: `v1` (default) or `v2`, the app served on the frontend port.
- `WAYPOINT_STACK_FRONTEND_PREVIEW_PORT`: optional; also serves the other app on this port as `frontend-preview`.
- `WAYPOINT_STACK_CONFIG`: backend config path override.
- `WAYPOINT_STACK_BACKEND_DATA_DIR`: backend data dir override.

`waypointd` reads its configuration once at startup; run
`waypointctl daemon restart` after changing any of these. From inside an agent
session a running daemon restarts in the environment it was started with, so set
the variable in `.env`; one exported in the session does not reach it.

State and logs normally live under the waypointctl state dir. Use
`waypointctl doctor` to print resolved paths and daemon socket information.
