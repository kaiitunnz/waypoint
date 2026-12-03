# Review and merge

## Review a report

- Read CI and the diff since the head you last reviewed (the whole diff the first time).
- Test the claims: rerun a decisive check, open the screenshots, try the behaviour where that is cheap.
- For a change that replaces an existing surface, list what the old one could do that the new one can't. Each drop is the human's call.
- Confirm each finding in the code before you send it.
- Record the reviewed head in the runbook.

## Fix messages

Before a follow-up to a watched worker, check its context (`waypoint-context`, "Re-drive"). Send one message with:

- numbered findings: `file:line`, the defect, a failing scenario, the fix wanted, the test wanted;
- what is decided as out of this pull request;
- what to rerun and report;
- last, the review-loop line: `Use /loop-revise before reporting.`, or without that skill `Follow <this skill>/references/revise-loop.md before reporting.`

The human's feedback goes through verbatim and quoted, with their attachments.

## The finalization gate

Use the human's wording from the runbook. Without one, offer them:

- `/loop-revise to clean up the code: remove unnecessary code, refactor for clean architecture, and trim docs and comments to the project's doc style. Restart the stack at the end.`
- For a worker without that skill, the same text starting `Follow <this skill>/references/revise-loop.md to clean up the code: ...`

Then:

1. Wait for the worker's turn to end (`waypoint sessions wait <sid> --until idle,awaiting_answer`).
2. Send the gate verbatim and alone: no `[wp-msg]` header and no message right behind it. Two messages in a row merge into one turn, and a slash command runs only at the start of a message. Confirm the worker turned `running`.
3. With no header, the worker reads it as the human's, so its brief must already say that it is yours.
4. Review what the gate changed.

## Final review

The whole pull request at its final head, by readers who did not write it: two fresh reviewers (your harness's subagents, or sessions), split by focus (correctness; design, tests and docs) or by area. Design, tests and docs weigh as much as correctness. A small, low-risk pull request you may review alone.

Brief each reviewer with:

- the pull request, its head and merge base;
- its purpose, the brief and the binding decisions;
- accepted deviations and known gaps, which it should not report;
- its focus;
- read-only: change nothing, restart nothing, message no session.

Reviewers run `/review-diff HEAD <merge-base>` in a detached worktree at the head where that skill is installed, else they use the checklist in [`revise-loop.md`](revise-loop.md).

Confirm each finding, then send a fix message. Review the fix as a delta; rerun the final review when the fix reshapes the change, and send the gate again when it is large enough to need cleanup.

## The human's review

Where the setup requires it, ask through the inbox: a required approval (merge, or changes needed), screenshots or a running build, and the steps to try. On "changes needed": fix message, delta review, ask again.

## Merge

Merge only as the setup allows, on a head covered by a clean final review and its delta reviews, with green CI and any approval the setup requires; pin the head (`gh pr merge --match-head-commit <sha>`). A later commit needs a delta review, CI again, and a new approval when what the human saw changed. When the human merges, tell them it is ready, wait, and confirm the pull request shows merged.

Even under a standing permission to merge, ask first about product or design decisions, scope changes, data migrations, security-sensitive changes and anything destructive.

When the main branch has moved and conflicts or overlaps, have the branch brought up to date by the project's git rules and re-verified.

## Deploy and health

Where the deploy is the human's, send them these commands and checks instead.

- Bring the deploy checkout to the merged main branch first: a restart deploys whatever is checked out there. Leave the human's uncommitted files alone.
- Tell workers that use the services, then run the runbook's command.
- Poll until the services are healthy (a restart may return before they are up), then try the change.
- A merge or restart your harness denies goes to the human, to run or to permit.

## Reap, in this order

Only after the merge, and once nothing is served from the worktree.

1. Copy the worker's notes, report and screenshots out of its worktree, next to the runbook.
2. Stop its backstop, and its watcher (`waypoint-context`, `stop`).
3. Delete throwaway sessions it left (`waypoint sessions tree <sid>`).
4. Remove its worktree's build and dependency folders: deleting the session removes the worktree, and a large one can stall the server.
5. `waypoint sessions delete <sid> --prune-branches`, then delete the remote branch (never a contributor's).
6. Delete the worker's agent transcript folders and scratch files. Waypoint keeps a deleted session's own folder; `waypoint maintenance prune-orphans --yes` removes those of every deleted session, the human's included, so run it only with their OK.

## FYI

After the merge and deploy, post a short inbox item with no required blocks: what shipped, how to see it, what is left.
