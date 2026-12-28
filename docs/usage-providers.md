# Usage providers

Usage providers surface account rate-limit usage that has no live coding session
behind it. A provider fetches its own account's usage directly and publishes it
to the home-page usage panel and `GET /api/usage` alongside the session-derived
Claude Code and Codex cards, so the card persists even when no session is
running. A session-derived card is named after the account its readings come
from; a reading that names no account counts under the account the session's
profile signs in as.

The subsystem is **opt-in and off by default**. With no enabled
`usage_providers` block, nothing is fetched, no background requests are made, and
no provider cards appear.

Two provider types are supported: **Lumid** and **OpenCode Go**; an entry
without a `type` is a Lumid entry.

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
   If `waypointd` is running, run `waypointctl daemon restart` first: it reads
   `.env` once, when it starts.

4. **Verify.** `waypoint usage --refresh` returns the Lumid account card and
   provider health; the home shows the account by its name, with the provider
   beside it.

Several PATs may resolve to the same Lumid account; the provider publishes one
card per account, taken from a PAT that could read the admin listing when there
is one. Removing a PAT (and restarting) drops any account that no configured
credential still observes.

## OpenCode Go

The OpenCode Go provider reads a subscription's limits from
`GET https://opencode.ai/inference/go/v1/usage` with `Authorization: Bearer
<key>`. It maps `rolling` to a 5-hour window (`5h`), `weekly` to the weekly
window (`Weekly`), and `monthly` to the monthly window (`Monthly`, with no fixed
length). The API reports whole-number percentages from 0 to 100 and a status of
`ok` or `rate-limited`. A `rate-limited` window shows as used up at 100% whatever
its `percent` says, and a percentage above 100 shows as 100%. Reset times are
shown as the API gives them: the rolling window's reset moves with each read
before its window starts, and the monthly window follows the billing cycle.

The usage endpoint carries no account, plan, tokens, costs or request counts. A
meter's percentage is used for any status other than `rate-limited`; a missing
or unusable meter is left out, an unreadable `resetsAt` hides only that window's
reset, and a response with no usable meter is `usage_unavailable`. A failed
refresh keeps the last-good card.

The provider names the account from `GET https://opencode.ai/console/api/v2/me`
with the same key: the key owner's email for a personal key, or the service
account's name for a service key. It reads the name once per backend run after
a successful usage read, and retries on later refreshes until it is answered.
When the name cannot be read, the card falls back to the entry's `label`
(default `OpenCode Go`); the name read records no provider error and leaves the
provider's health to the usage endpoint. After a restart the name is read
again, and the card shows the entry's `label` until it resolves. Only the name
is kept; the rest of the response (workspace, key metadata, role, permissions,
scopes and links) is ignored.

The account key derives from the entry's `id`, not the key or the name, so
replacing a key under the same entry keeps session selections and telemetry
history, and a name change under the same entry updates the card, picker and
session readouts in place. Separate entries remain separate accounts even when
they resolve to the same name.

### Setup

1. **Provide one API key per entry by environment variable.** Waypoint never
   reads a key from `waypoint.yaml`. Set the named variable (for example
   `OPENCODE_API_KEY`) in the repo-root `.env` or your service manager's secret
   store:
   ```bash
   OPENCODE_API_KEY=ocgo_live_key
   ```
   The OpenCode CLI reads `OPENCODE_API_KEY` itself, so when an entry names that
   variable, OpenCode sessions receive it only when it is set in the session's
   launch environment.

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
   An entry holds one API key; several subscriptions are several entries, each
   with its own `id`, `token_env` and `label`.

3. **Restart the backend.** Configuration is read at startup:
   ```bash
   waypointctl restart backend
   ```
   If `waypointd` is running, run `waypointctl daemon restart` first: it reads
   `.env` once, when it starts.

4. **Verify.** `waypoint usage --refresh` returns the OpenCode Go account card
   and provider health; the home shows the account by its name, with the provider
   beside it.

## Refresh

Enabled providers refresh once at startup and then every
`refresh_interval_seconds`. `POST /api/usage/refresh` (the panel's refresh
button and `waypoint usage --refresh`) refreshes providers and session sources
together. The latest successful snapshot is durable across restart. A failed
refresh leaves the last-good snapshot in place, and it is marked stale once its
last success is older than two refresh intervals or 10 minutes, whichever is
longer.

## Health states

A provider reports coarse, safe states for each refresh, visible in the usage panel
and `GET /api/usage` even when no account resolves:

| State | Meaning |
|---|---|
| `missing_token` | `token_env` is unset or empty. |
| `identity_failed` | The credential was refused: OpenCode Go 401, or Lumid `/user` did not authenticate the PAT. |
| `permission_denied` | Access refused: OpenCode Go 403 (no Go subscription), or Lumid refused the PAT its Claude usage. |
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
same backend, launch target, and account profile. With no spawner to inherit
from, or an unavailable spawner selection, it takes its profile's default. A
preset carries only a provider selection.

Changing the source in settings never restarts or interrupts the agent.
Switching to a provider projects that account's cached snapshot immediately;
switching back runs the plugin refresh. A provider-selected session refreshes
only through its provider, coalesced onto one upstream request.

A removed or unrefreshable provider/account retains its last-good projection
marked stale/unavailable rather than falling back to plugin data, and a
scheduled run with a now-unavailable selection fails instead of launching under
an unintended source. The projection reuses the provider's own dashboard card
and telemetry facts, so it is never counted twice.

### Default source from an account profile

An [account profile](account_profiles.md) can name a provider with
`usage_provider: <provider id>`. A new session on it starts on that provider's
account: from either launch form, the CLI or API, a schedule, thread import or
the assistant. The default yields to a source you choose, to a preset's
provider and, for a spawned child on the same account, to the spawner's source.
A preset saved on the plugin source does not choose it.

The default applies while the provider is enabled and reports exactly one
account. Otherwise the session starts on the plugin source, and no launch fails
for it; `waypoint accounts doctor` says why. A schedule resolves the default when
it fires, and one saved on the plugin source without recording a choice takes it
too. A profile that names a provider that is not configured stops the backend at
startup.

Switching a session onto the profile takes the default, unless you choose a
source in the same change (`--usage-limit-source` with `--account-profile` in
`waypoint sessions settings`). Switching away returns the session to the plugin
source if it is still on the old profile's provider and that provider reports at
most one account. Existing sessions keep their source.

The personal assistant's settings offer **Usage limits from** as other sessions
do. A new assistant thread on the same agent account keeps the current source;
one on another agent or account profile, or an attached thread, takes its
profile's default. A source chosen with the change applies to the new thread.

## Security

Keys for every configured entry are taken out of the backend's environment at
startup, so sessions do not receive them; a session's own launch environment can
still set one. Terminal sessions already running at the restart keep the
environment they started with until they are relaunched. An agent runs as the
same user, so it can still read `.env` or the backend's initial environment.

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
