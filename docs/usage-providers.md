# Usage providers

Usage providers surface account rate-limit usage that has no live coding session
behind it. A provider fetches its own account's usage directly and publishes it
to the home-page usage panel and `GET /api/usage` alongside the session-derived
Claude Code and Codex cards, so the card persists even when no session is
running.

The subsystem is **opt-in and off by default**. With no enabled
`usage_providers` block, nothing is fetched, no background requests are made, and
no provider cards appear.

Two provider types are supported: **Lumid** and **OpenCode Go**.

## Lumid

The Lumid provider identifies each configured personal-access token (PAT) via
`GET https://lum.id/api/v1/user`, then publishes that account's usage from
`GET https://lum.id/api/v1/me/claude-usage`. It maps the response to a short
window and a 7-day window with used/limit tokens and percentages. Both count
only the pooled Claude models, which are the ones Lumid limits. The short
window takes the label Lumid reports (`short_window_label`, such as `4h` or
`90m`) with the matching length, and 4 hours without a usable one. The limits
are the account's own caps; an account with none, or an unlimited one, shows
its usage without a limit.

The 7-day request count, cost (`total_cost_7d`) and per-model usage
(`model_breakdown`) cover every model, including those without a limit such as
DeepSeek. Costs are in US dollars.

A PAT that may read `GET https://lum.id/api/v1/admin/claude-user-usage` also
gets, from its own row (matched on email, case-insensitively), the time of the
last request and the Opus quota: a `<short> Opus` (such as `4h Opus`) and a
`Weekly Opus` window, each shown while the account has an Opus limit and has used
Opus in that window. Each carries the scope `Opus` and resets with the account's
window. Lumid caches the listing and can reset a window early, so a row counts
only while its reset for the window equals the account's own.

The listing is optional, may take up to 20 seconds, and a failed read never fails
the refresh. When it cannot be read just now, the account keeps its last Opus
windows while they belong to its current window, and its last request. When
Lumid refuses the PAT, or the listing has no row for the account, the Opus
windows and the last request are dropped; a row with no Opus limit drops only the
Opus windows. Other users in the listing are never shown.

Each window shows its reset time when Lumid supplies one. Lumid sends an empty
string for the reset of a window with no usage and `0001-01-01T00:00:00Z` for the
last request of an account that made none, and the listing may omit a time; each
is hidden on its own.

### Setup

1. **Provide the token(s) by environment variable.** Waypoint never reads a PAT
   from `waypoint.yaml`. Set `LUMID_TOKENS` in the repo-root `.env` (or your
   service manager's secret store). Comma-separate multiple PATs:
   ```bash
   LUMID_TOKENS=lm_pat_live_first,lm_pat_live_second
   ```

2. **Enable it in `backend/waypoint.yaml`:**
   ```yaml
   usage_providers:
     - id: lumid
       type: lumid
       enabled: true
       token_env: LUMID_TOKENS
       label: Lumid
       refresh_interval_seconds: 300   # 60–3600
   ```

3. **Restart the backend.** Configuration is read at startup:
   ```bash
   waypointctl restart backend
   ```

4. **Verify.** `waypoint usage --refresh` returns the Lumid account card and
   provider health; the home panel shows it tagged `Lumid`.

Several PATs may resolve to the same Lumid account; the provider publishes one
card per account, taken from a PAT that could read the admin listing when there
is one. Removing a PAT (and restarting) drops any account that no configured
credential still observes.

## OpenCode Go

The OpenCode Go provider reads an OpenCode Go subscription's limits from
`GET https://opencode.ai/inference/go/v1/usage` with `Authorization: Bearer
<key>`. It maps the response to three account windows: `rolling` as a 5-hour
window (`5h`), `weekly` as the weekly window (`Weekly`), and `monthly` as the
monthly window (`Monthly`, with no fixed length). The API reports whole-number
percentages from 0 to 100 and a status of `ok` or `rate-limited`; a
`rate-limited` window shows as used up at 100%. Reset times are shown as the
API gives them: the rolling window's reset moves with each read before its
window starts, the weekly window resets Mondays 00:00 UTC, and the monthly
window follows the billing cycle.

The API names no account, plan, tokens, costs or request counts. Each meter is
read leniently: a missing or unusable meter is left out, and an unreadable
`resetsAt` hides only that window's reset. A response with no usable meter is
`usage_unavailable`. A failed refresh keeps the last-good card. The card is
named by the entry's `label` (default `OpenCode Go`). Its account key derives
from the entry, not the key, so replacing a key under the same entry keeps
session selections and telemetry history.

### Setup

1. **Provide one API key per entry by environment variable.** Waypoint never
   reads a key from `waypoint.yaml`. Set the named variable (for example
   `OPENCODE_API_KEY`) in the repo-root `.env` or your service manager's secret
   store:
   ```bash
   OPENCODE_API_KEY=ocgo_live_key
   ```

2. **Enable one entry per subscription in `backend/waypoint.yaml`:**
   ```yaml
   usage_providers:
     - id: opencode-go
       type: opencode_go
       enabled: true
       token_env: OPENCODE_API_KEY
       label: OpenCode Go
       refresh_interval_seconds: 300   # 60–3600
   ```
   The API cannot tell two keys apart, so several subscriptions are several
   entries, each with its own `id`, `token_env` and `label`.

3. **Restart the backend.** Configuration is read at startup:
   ```bash
   waypointctl restart backend
   ```

4. **Verify.** `waypoint usage --refresh` returns the OpenCode Go account card
   and provider health; the home panel shows it.

An entry without a `type` is a Lumid entry. A 401 from the usage endpoint is
`identity_failed`; a 403 (no Go subscription) is `permission_denied`; a timeout
or connection error is `network`; any other status or unusable body is
`usage_unavailable`. Redirects are not followed.

## Refresh

Enabled providers refresh once at startup and then every
`refresh_interval_seconds`. `POST /api/usage/refresh` (the panel's refresh
button and `waypoint usage --refresh`) refreshes providers and session sources
together. The latest successful snapshot is durable across restart; a failed
refresh leaves the last-good snapshot in place, marked stale.

## Health states

A provider reports coarse, safe states for each refresh, visible in the usage panel
and `GET /api/usage` even when no account resolves:

| State | Meaning |
|---|---|
| `missing_token` | `token_env` is unset or empty. |
| `identity_failed` | OpenCode Go answered 401 (no valid key); for Lumid, `/user` did not authenticate the PAT. |
| `permission_denied` | OpenCode Go answered 403 (the key has no Go subscription); for Lumid, Lumid refused the PAT its Claude usage. The last-good card stays stale. |
| `usage_unavailable` | The usage endpoint returned an unexpected or malformed response, or any other HTTP status. |
| `network` | The request timed out or could not connect. |

States are counted per credential. An account whose bucket has a
`health.last_success_at` at or after the provider's `last_attempt_at` worked on
the latest read, and the Usage page shows the provider's problem only on the
other accounts.

## Per-session usage limit source

A session's rate-limit readout defaults to its coding-agent plugin resolver
(`usage_limit_source: plugin`). A session may instead read one enabled provider
account (`usage_limit_source: usage_provider` with `usage_provider_id` and an
opaque `usage_provider_account_key`). The selection is durable across restart,
schedule firing, and reload.

Choose it under **Advanced → Usage limit source** in the launch sheet (New and
Schedule) and in the session settings modal: a provider with one account is a
single option (`Lumid — user@example.com`), one with several reveals an account
picker. The CLI takes `--usage-limit-source`, `--usage-provider`, and
`--usage-provider-account` on `sessions start`, `schedule create`, and
`presets create`/`update`; the API
takes the same fields on create/schedule plus a dedicated non-restart
`PATCH /api/sessions/{id}/usage-limit-source`, and `GET /api/usage-provider-options`
(and launch bootstrap) list the current choices. Only opaque account keys and
server-derived labels cross the wire.

`/new`, fork, side-question fork, and clearing the assistant's context copy the
source session's selection, and fail with the reason when it is unavailable. A
spawned child that sets no source inherits its spawner's when both run on the
same backend, launch target, and account profile, and uses the plugin source
when the spawner's selection is unavailable. A preset carries only a provider
selection.

Changing the source in settings never restarts or interrupts the agent.
Switching to a provider projects that account's cached snapshot immediately;
switching back runs the plugin refresh. A provider-selected session refreshes
only through its provider, coalesced onto one upstream request.

A removed or unrefreshable provider/account retains its last-good projection
marked stale/unavailable rather than falling back to plugin data, and a
scheduled run with a now-unavailable selection fails instead of launching under
an unintended source. The projection reuses the provider's own dashboard card
and telemetry facts, so it is never counted twice.

## Security

Provider credentials (Lumid PATs and OpenCode Go API keys) live only in process
memory. At startup the runtime takes the value of every configured entry's
`token_env` out of `os.environ`, including disabled entries, and holds it in
memory for the providers. Local terminal launches also unset those variable
names in their command prefix, since a tmux server started earlier keeps its
own environment for new panes; the tmux server's environment itself is left
unchanged. A value set explicitly in a session's own launch environment still
reaches that session. Other agent processes and probes inherit the cleaned
backend environment, and remote targets receive only the session's launch
environment. An agent runs as the same user, so it can still read `.env` or
the backend process's initial environment through `/proc`; keys are not passed
to sessions through the environment.

Credentials are never stored, logged, returned by the API, or written to
telemetry, and are not included in exception messages; request headers are
redacted in diagnostics. The durable store holds normalized snapshots and
non-reversible HMAC digests only. Provider requests read fixed HTTPS origins
and do not mutate provider state; redirects are disabled.

## Telemetry

When `telemetry_enabled` is true, each provider snapshot also becomes an
account-scoped `limit_snapshot` fact, keyed by a pseudonymous account digest and
gated by `telemetry_local_labels` like every other account label. See
[`telemetry.md`](telemetry.md#provider-limits).
