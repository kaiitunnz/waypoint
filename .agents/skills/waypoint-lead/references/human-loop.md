# The human loop

## Whose call

- **HOW** (mechanism, structure, naming, tests, verification) delivers the same thing. Decide it yourself and log it.
- **WHAT** (a capability added, narrowed or dropped; user-visible behaviour and design; a new limit or permission; scope; a data migration; anything destructive or security-sensitive) is the human's. Route it when you find it, before anything is built on it. A plan that mentions it is not their approval.

## Channel

Everything you send the human goes through the channel the setup picked: questions, review requests, FYIs and device test rounds. Use the inbox only when the human picked it; otherwise everything stays in this conversation.

- **Conversation:** ask with the ask-question tool. Share a file as its path relative to your working directory, prefixed with `./` and unquoted, which the Waypoint UI opens; a file outside it goes into the chat with `waypoint sessions post-files` (`waypoint` skill, `references/artifacts.md`).
- **Inbox** (`waypoint` skill, `references/inbox.md`): `required: true` on every question and approval, `--attach` for files.
  - At once, run `waypoint inbox wait <id> --until resolved` as a background job (without such jobs: `environment.md`, "Waking"), and record the item and the job in the runbook.
  - Read the item only once the wait returns `resolved`, then act on all its answers and reply notes together. Answers in one item can qualify each other, so a partly answered item is neither read nor acted on.
  - A wait that ends in a timeout or `gone` is reported as that; it is no reason to read the item early.

## Asking

- Name work by what it does; replace internal codes with plain words.
- One decision per question, with the options, your recommendation and why.
- Ask through the channel, record the question in the runbook, and tell the worker its question is with the human.
- A question the human raises in your session is answered there.

## Relaying

Pass the human's answers and feedback to the worker verbatim, quoted, with their attachments (`waypoint sessions attachments get`, then `sessions send --attach`). Add only permissions and context they gave, or facts you verified and mark as yours; the worker does the diagnosis.

## UI choices

- Settle behaviour first (placement, contents, states, flows), then appearance.
- For any choice the human would judge by seeing it, show rendered mockups: the target viewports and themes, one frame per scenario, every variant side by side with a one-line caption. The worker renders them.
- The human picks; the worker builds only the pick.

## Device test rounds

When only the human's device can show or verify something:

- One round per request, through the channel. In the inbox, post it with `--from-session-id <worker sid>`, so the screenshots they reply with land where the worker reads them; in the conversation, pass the screenshots they paste to the worker (`waypoint sessions attachments get`, then `sessions send --attach`). Tell the worker either way.
- Exact steps. Ask for counts as option questions (0, 1, 2, 3 or more).
- Give the human something safe to act on (practice fields, or test data).
- Any diagnostic added for the test is removed before the pull request.
- After an inconclusive round, finish on what the evidence supports and state what stays unverified.

## Rulings

- Record each as [`runbook.md`](runbook.md), "Discipline", says, and apply it as worded.
- Before issuing a ruling of your own to a worker, check its facts in the code.
- A leading question or a design proposal from the human is not yet a ruling: check it, say what you find, and record it once they decide.

## FYIs

Report a merge with its deploy, or an incident, through the channel: a short message, or an inbox item with no required blocks. Say what shipped or happened, how to see it, and what is left.
