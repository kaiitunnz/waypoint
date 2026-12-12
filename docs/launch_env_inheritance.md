# Launch environment inheritance

A launch can start with some of an existing session's environment variables without the client ever receiving a value. `POST /api/sessions` and `POST /api/schedules` take an optional field:

```json
{ "inherit_launch_env": { "session_id": "claude_code-1a2b3c4d", "keys": ["GH_TOKEN", "UV_CACHE_DIR"] } }
```

The API copies each named variable from the source session's private launch environment into the request's `launch_env`, before the request is validated, as it overlays a preset. The runtime, the scheduler and the agent plugins never see the field. A client learns a session's variable names from `GET /api/sessions/{id}/launch-settings` (`launch_env_keys`) and nothing else about them.

## Rules

- **Precedence.** A value in the request's own `launch_env` wins over an inherited one. A preset's variables apply only when the request carries none of its own, and then win over an inherited one.
- **Explicit environment.** Naming at least one key makes `launch_env` explicit, so the agent's default environment is not added; the v2 launch form always sends its own rows. A request that names no key is unchanged.
- **Refusals.** An unknown source session is a 404. The personal assistant, a key the source does not hold and a protected key are 400s. Messages name keys and never values.
- **Protected keys.** `WAYPOINT_SESSION_ID` is owned by the runtime. While the source has an account profile, the agent's config-dir variable (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) is owned by that profile: a copy would start a launch on another account, or on Default, in the old account's directory. These are the `protected_launch_env_keys` that `launch-settings` returns.
- **Targets.** The request's launch target is not compared with the source's: the API copies what the source holds. The v2 launch form offers the source only while it launches on the source's own target, as the variables belong to that host.
- **Schedules.** A schedule copies the values when it is created, as a preset's values are copied. Later changes to the source session do not reach it.
- **Presets.** A preset's values can be read back by the browser, so a client does not save inherited variables into one.

## In the v2 launch form

Over a session, the launch form offers **Same as this session** as the first choice of its presets list. It fills the form from the session and lists its variables by key, masked, each kept, replaced or removed. Kept rows travel as `keys`; a replaced row travels as a value in `launch_env`.
