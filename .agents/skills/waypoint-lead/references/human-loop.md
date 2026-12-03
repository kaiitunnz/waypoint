# The human loop

## Whose call

- **HOW** (mechanism, structure, naming, tests, verification) delivers the same thing. Decide it yourself and log it.
- **WHAT** (a capability added, narrowed or dropped; user-visible behaviour and design; a new limit or permission; scope; a data migration; a destructive or security-sensitive step) is the human's. Route it when you find it, before anything is built on it. A plan that mentions it is not their approval.

## Asking

- Name work by what it does; replace internal codes with plain words.
- One decision per question, with the options, your recommendation and why.
- After setup, post through the inbox (`waypoint` skill, `references/inbox.md`): `required: true` on every question and approval, `--attach` for files.
- At once, run `waypoint inbox wait <id> --until update --since <version>` as a background job (without such jobs: `environment.md`, "Waking"), and record the item and the job in the runbook. Tell the worker its question is with the human.
- On each wake, read the item: each block's `answered_at`, and reply notes, which can arrive while it is open. Wait again until the answer is there.
- `<version>` is always that of the item as you last read it (at first, as posted): without `--since`, an answer that lands between two waits is missed.
- A question the human raises in your session is answered there.

## Relaying

Pass the human's answers and feedback to the worker verbatim, quoted, with their attachments (`waypoint sessions attachments get`, then `sessions send --attach`). Add only permissions and context they gave, or facts you verified and mark as yours; the worker does the diagnosis.

## UI choices

- Settle behaviour first (placement, contents, states, flows), then appearance.
- For any choice the human would judge by seeing it, show rendered mockups, not descriptions: the target viewports and themes, one frame per scenario, every variant side by side with a one-line caption. The worker renders them.
- The human picks; the worker builds only the pick.

## Device test rounds

When only the human's device can show or verify something:

- One inbox item per round, posted with `--from-session-id <worker sid>`, so the screenshots they reply with land where the worker reads them. You still run the wait and tell the worker.
- Exact steps. Ask for counts as required option questions (0, 1, 2, 3 or more), not free text.
- Give the human something safe to act on (practice fields in the item, or test data), so nothing real is touched.
- Any diagnostic added for the test is removed before the pull request.
- After an inconclusive round, finish on what the evidence supports and state what stays unverified.

## Rulings

- Record each as [`runbook.md`](runbook.md), "Discipline", says, and apply it as worded.
- Before issuing a ruling of your own to a worker, check its facts in the code.
- A leading question or a design proposal from the human is not yet a ruling: check it, say what you find, and record it once they decide.

## FYIs

Report a merge with its deploy, or an incident, as a short inbox item with no required blocks: what shipped or happened, how to see it, what is left.
