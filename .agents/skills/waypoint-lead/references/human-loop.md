# The human loop

## Whose call

- **HOW** (mechanism, structure, naming, tests, verification) delivers the same thing. Decide it yourself and log it.
- **WHAT** (a capability added, narrowed or dropped; user-visible behaviour and design; a new limit or permission; scope; a data migration; anything destructive or security-sensitive) is the human's. Route it when you find it, before anything is built on it. A plan that mentions it is not their approval.

## Asking

- Name work by what it does; replace internal codes with plain words.
- One decision per question, with the options, your recommendation and why.
- After setup, ask where the setup says: in the conversation, with the ask-question tool, or through the inbox (`waypoint` skill, `references/inbox.md`), with `required: true` on every question and approval and `--attach` for files. Record the question in the runbook and tell the worker its question is with the human.
- For an inbox item, at once run `waypoint inbox wait <id> --until resolved` as a background job (without such jobs: `environment.md`, "Waking"), and record the item and the job in the runbook.
- Read the item only once the wait returns `resolved`, then act on all its answers and reply notes together. Answers in one item can qualify each other, so a partly answered item is neither read nor acted on.
- A wait that ends in a timeout or `gone` is reported as that; it is no reason to read the item early.
- A question the human raises in your session is answered there.

## Relaying

Pass the human's answers and feedback to the worker verbatim, quoted, with their attachments (`waypoint sessions attachments get`, then `sessions send --attach`). Add only permissions and context they gave, or facts you verified and mark as yours; the worker does the diagnosis.

## UI choices

- Settle behaviour first (placement, contents, states, flows), then appearance.
- For any choice the human would judge by seeing it, show rendered mockups: the target viewports and themes, one frame per scenario, every variant side by side with a one-line caption. The worker renders them.
- The human picks; the worker builds only the pick.

## Device test rounds

When only the human's device can show or verify something:

- One inbox item per round, posted with `--from-session-id <worker sid>`, so the screenshots they reply with land where the worker reads them. You still run the wait and tell the worker.
- Exact steps. Ask for counts as required option questions (0, 1, 2, 3 or more).
- Give the human something safe to act on (practice fields in the item, or test data).
- Any diagnostic added for the test is removed before the pull request.
- After an inconclusive round, finish on what the evidence supports and state what stays unverified.

## Rulings

- Record each as [`runbook.md`](runbook.md), "Discipline", says, and apply it as worded.
- Before issuing a ruling of your own to a worker, check its facts in the code.
- A leading question or a design proposal from the human is not yet a ruling: check it, say what you find, and record it once they decide.

## FYIs

Report a merge with its deploy, or an incident, as a short inbox item with no required blocks: what shipped or happened, how to see it, what is left.
