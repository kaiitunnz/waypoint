# Review and merge

## Review a report

- Read CI and the diff since the head you last reviewed (the whole diff the first time).
- Test the claims: rerun a decisive check, open the screenshots, try the behaviour where that is cheap.
- For a change that replaces an existing surface, list what the old one could do that the new one can't. Each drop is the human's call.
- Confirm each finding in the code before you send it.
- Record the reviewed head in the runbook.

## Fix messages

Before a follow-up to a watched worker, check its context (`waypoint-context`, "Re-drive"). Send one message with:

- the `[wp-msg from=<lead> reply-to=<lead>]` header, without which the worker reads it as the human's;
- numbered findings: `file:line`, the defect, a failing scenario, the fix wanted, the test wanted;
- what is decided as out of this pull request;
- what to rerun and report;
- last, the review-loop line: `Use /loop-revise before reporting.`, or without that skill `Follow <this skill>/references/revise-loop.md before reporting.` For a small round, add that it covers only these fixes.

Relay the human's feedback as [`human-loop.md`](human-loop.md) says.

## The finalization gate

Use the human's wording from the runbook. Without one, offer them:

- `/loop-revise to clean up the code: remove unnecessary code, refactor for clean architecture, and trim docs and comments to the project's doc style.`
- For a worker without that skill, the same text starting `Follow <this skill>/references/revise-loop.md to clean up the code: ...`
- For a worker that holds a lease, add `Restart the stack at the end.`

Then, with its context checked as before any follow-up:

1. Wait for the worker's turn to end (`waypoint sessions wait <sid> --until idle,awaiting_answer,exited,error`); handle an exit or error first.
2. Send the gate verbatim and alone: no `[wp-msg]` header and no message right behind it. Two messages in a row merge into one turn, and a slash command runs only at the start of a message. Confirm the worker turned `running`.
3. With no header, the worker reads it as the human's, so its brief must already say that it is yours.
4. Review what the gate changed.

## Final review

The whole pull request at its final head, by readers who did not write it: two fresh reviewers (your harness's subagents, or sessions), split by focus (correctness; design, tests and docs) or by area. Design, tests and docs weigh as much as correctness. A small, low-risk pull request you may review alone.

Brief each reviewer with:

- the pull request, its head and merge base;
- its purpose, the brief and the binding decisions;
- the runbook's decisions log, each call with its reason;
- accepted deviations and known gaps, which it should not report;
- its focus;
- read-only: change nothing, restart nothing, message no session.

Reviewers run `/review-diff HEAD <merge-base>` in a detached worktree at the head where that skill is installed, else they use the checklist in [`revise-loop.md`](revise-loop.md).

Confirm each finding, then send a fix message. After it, as after any later finding, review the fix as a delta and check CI. The gate and the final review run again only when the fix is large or reshapes the change.

## The human's review

Where the setup requires it, ask through the inbox: a required approval (merge, or changes needed), screenshots or a running build, and the steps to try. On "changes needed": fix message, delta review, ask again.

## Merge

Merge only as the setup allows, on a head covered by a clean final review and its delta reviews, with green CI and any approval the setup requires; pin the head (`gh pr merge --match-head-commit <sha>`). A later commit needs a delta review, CI again, and a new approval when what the human saw changed. When the human merges, ask through the inbox with a required approval they answer once merged, then confirm the pull request shows merged.

Even under a standing permission to merge, ask first about product or design decisions, scope changes, data migrations, security-sensitive changes and anything destructive.

When the main branch has moved and conflicts or overlaps, have the branch brought up to date by the project's git rules and re-verified.

## Deploy and health

Where the deploy is the human's, send them these commands and checks instead.

- Fast-forward the deploy checkout to the merged main branch first: a restart deploys whatever is checked out there. If it is on another branch or the update touches uncommitted files, ask the human.
- Tell workers that use the services, then run the runbook's command.
- Poll until the services are healthy (a restart may return before they are up), then try the change.

## Reap, in this order

Only when all hold: the pull request shows merged; nothing is served from the worktree (where the human deploys, once they say so); the worktree holds no uncommitted or unpushed work you want; the session is not pinned.

1. Copy the worker's notes, report and screenshots out of its worktree, next to the runbook, and download its attachments (`waypoint sessions attachments list`, `get`): deleting the session removes them.
2. Stop its backstop. Have it delete any throwaway sessions still under it (`waypoint sessions tree <sid>`), and remove your reviewers' worktrees.
3. Remove its worktree's build and dependency folders: deleting the session removes the worktree, and a large one can stall the server.
4. `waypoint sessions delete <sid> --prune-branches`, which deletes the branch the worktree has checked out. Delete the spawn branch too if it differs, then the remote branch (never a contributor's).
5. Stop its watcher (`waypoint-context`, `stop`), which removes its state.
6. Delete the scratch files its report names, and the transcript folders its agent keeps for this worktree and its throwaways. Check each folder is theirs (Claude Code names them after the working directory, under `~/.claude/projects/`); leave any you cannot tell. Waypoint keeps a deleted session's own folder; `waypoint maintenance prune-orphans --yes` removes those of every deleted session, the human's included, so run it only with their OK.
