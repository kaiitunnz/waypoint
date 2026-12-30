# Pending asks

The pending-asks feed lists every request that is waiting on the human across all
live sessions: `AskUserQuestion` questions, tool approvals, and plan approvals.
Each item carries what an inline answer needs; answers use the per-session
endpoints.

Plugin obligations are in [`coding_agent_plugins.md`](coding_agent_plugins.md).

## API

`GET /api/pending-asks` returns a snapshot:

```json
{
  "epoch": "9f3c01ab",
  "revision": 12,
  "items": [ { "id": "question:s1:toolu_01", "kind": "question", "...": "..." } ]
}
```

The global `/ws/sessions` stream sends the same snapshot as a
`{"type": "pending_asks", "payload": <snapshot>}` frame right after its initial
`session_list_update`, and again whenever the list changes. Frames are complete
snapshots. A client applies one when its `epoch` differs from the held one (the
backend restarted) or its `revision` is higher; `revision` increases whenever
the item list changes.

Items are ordered by `created_at`, oldest first, then by `session_id` and
`sequence`.

## Items

| Field | Meaning |
| --- | --- |
| `id` | `"<kind>:<session_id>:<request id>"`, stable for the life of the request |
| `kind` | `question`, `approval`, or `plan_approval` |
| `session_id`, `session_title`, `session_backend`, `spawner_session_id` | The asking session; `spawner_session_id` marks a subagent session |
| `created_at`, `sequence` | Timestamp and sequence of the request's event |
| `availability` | `actionable`, `starting` (asked, not yet able to take a reply), or `unavailable` (not reachable now, may recover) |
| `title`, `body` | Headline and body text for a list row; `body` is null when it would repeat `title`, and on every `plan_approval` item (the text is in `plan.text`) |

A `question` item carries a `question` payload, an `approval` item an `approval`
payload, and a `plan_approval` item a `plan` payload; the other two payload
fields are omitted.

**`question`** — `{tool_use_id, questions: [{question, header, multi_select, options_only, options: [{label, description, recommended}]}]}`.
`label` is the answer value, verbatim. `recommended` is true when the label ends
with "(Recommended)", ignoring case and surrounding whitespace. Where
`options_only` is true, only a listed label answers the question. Answer with
`POST /api/sessions/{id}/answer-question` (`tool_use_id`, `answer`, `answers`) or
decline with `.../cancel-question`. The answer response's `returned_input` is
text the answer made the agent hand back unsent, else null.

**`approval`** — `{approval_id, tool_name, tool_input, tool_input_truncated, decisions, supports_note, call_verified, tool_use_id, subagent, summary, dialog_notes}`.
`decisions` is the agent's approval vocabulary and `supports_note` says whether
a note may accompany the decision. Answer with
`POST /api/sessions/{id}/approve` (`decision`, `text`, `approval_id`).
`call_verified`, `tool_use_id` and `subagent` are
[call verification](#call-verification). `summary` is the agent's
[description of the call](coding_agent_plugins.md#call-summaries), or null.
`dialog_notes` lists what the agent's prompt says besides the call, such as why
it asks, or is null.

**`plan`** (on `plan_approval` items) — `{plan_id, text, decisions, supports_note, resolve_via, call_verified, tool_use_id}`.
`resolve_via` names the endpoint: `approve` answers through
`POST /api/sessions/{id}/approve` with `approval_id` set to `plan_id`;
`approve_plan` answers through `POST /api/sessions/{id}/approve-plan` with
`plan_item_id` set to `plan_id`. An approval request whose plan text is empty is
listed as a plain `approval`.

## Call verification

Approval and plan items from a transport that reads dialogs off a screen say
whether the call they show is confirmed as the one a reply answers:

| Field | Meaning |
| --- | --- |
| `call_verified` | `true`: the agent itself filed the request, it is consistent with what the screen shows, and no other request of its tool is waiting. An approval's `tool_name` and `tool_input` are the call's; a plan's `text` is the content of the plan file the screen names. `false`: the item is not confirmed, and what it shows may not be what a reply answers |
| `tool_use_id` | The matched call's id, where the transcript holds the call; else null |
| `subagent` | The type or name of the Claude subagent asking, when the request is one's |

These fields are `null` on items from a transport that names its calls natively,
so a client gates only screen-read transports on `call_verified`. The v2 app's
home and Needs you decide a verified item like any other agent's, and send an
unverified one to the session's Terminal view. The session's page answers either,
and says which cannot be verified.

For `claude_tty`
([matching rules](coding_agent_plugins.md#the-claude_tty-composition)):

- Claude files each permission request with Waypoint as it asks it, and only a
  filed request is verified. A session without that
  [hook](coding_agent_plugins.md#the-permission-hook) has no verified item; its
  requests are decided on the session's page or in the terminal. An item whose
  call is read from the transcript alone still carries the call's input.
- With two requests of one tool waiting, neither is confirmed until one is left.
- Inputs the dialog does not draw, such as a Bash `timeout` or an `Agent`
  prompt, are not compared with the screen.
- A reply is refused with `400` when the terminal no longer shows the request,
  it cannot be confirmed there, or the file behind an edit's diff has changed,
  and the request on screen is raised as a new item.

## Bounded payloads

Each string in an `approval`'s `tool_input` longer than 2,000 characters is cut
to 2,000 characters plus `…`, and `tool_input_truncated` is true. An approval's
`summary`, each of its `dialog_notes`, and an item's `title` and `body`, are cut
the same way, without setting that flag. The full input stays in the session
transcript. Plan text and question prompts are never cut.

## What stays listed

An item is listed while its request is open and still answerable:

- A question stays until a paired result, an answer, a cancellation, or a
  closure note resolves it. A question the agent cannot reach now is
  `unavailable`; one the agent has ended is dropped.
- An approval stays until a resolution note or an invalidation resolves it, and
  only while the transport still holds that request. A request left open in the
  transcript after a terminate or a restart is not listed.
- A plan reported by the agent stays until a decision is recorded or a newer
  plan replaces it.
- Sessions that have exited and throwaway telemetry sessions contribute nothing.
  Approvals and plans also need a structured transport, and a session in an
  error state contributes its questions only.
