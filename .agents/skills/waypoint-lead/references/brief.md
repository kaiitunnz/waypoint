# Worker brief

One file per item, with a short label for it (`<LABEL>` below). It carries everything the worker needs, with full paths the worker can read. For a worker on another host, copy the brief and this skill's `references/` folder to that host.

## Pointer message

Send a pointer to the file: a long message can sit unsubmitted in a terminal-driven session.

```
[wp-msg from=<lead> reply-to=<lead>] Your brief is <brief path>. Read it whole and follow it. <dev-loop line>
```

## Send lines

Three lines reach a worker verbatim. The runbook records each per preset: the human's wording, else the default below. A skill form is for a worker whose agent has the skill (`waypoint-subagents`, `references/spawn-and-poll.md`), in that agent's invocation syntax.

| Line | With the skill | Without it |
|---|---|---|
| Dev-loop, in the pointer and the brief | `Use /loop-dev to implement. <permissions>` | `Follow <this skill>/references/dev-loop.md to implement. <permissions>` |
| Review-loop, ending a fix message | `Use /loop-revise before reporting.` | `Follow <this skill>/references/revise-loop.md before reporting.` |
| Finalization gate | `/loop-revise to clean up the code: remove unnecessary code, refactor for clean architecture, and trim docs and comments to the project's doc style.` | The same text, starting `Follow <this skill>/references/revise-loop.md to clean up the code:` |

`<permissions>` is what the human lets the worker do (tools, restarts). The gate for a worker that holds a lease ends with `Restart the stack at the end.`

## Template

```
You are implementing `<PR title>` in <project>, as a subagent of the lead session <lead>.

<dev-loop line>

## Goal
<the problem, in the human's words where they gave them; what you found; what done looks like>

## The human's decisions (binding)
<quoted rulings and picks>

## Open choices
<product or design choices not settled yet. For one the human would judge by seeing it: render the variants, send me their paths and wait for the pick before building it>

## Your call
<the HOW left open>

## Out of scope
<neighbouring work; other workers' files and servers>

## Acceptance
<one line per observable result, with its evidence: command output, test, screenshot, before and after numbers>

## Safety (binding)
- Every session you launch is a throwaway on a small model, titled as one. Delete it when you are done.
- Apart from your messages to me, send to, approve, answer, interrupt, terminate or delete only your own throwaways. Check the id against your list first, in scripts too.
- The human's sessions, presets and schedules are read-only.
- Post no inbox items: they reach the human's phone.
- Temporary files go under <scratch folder>.
- <what else in `environment.md` this item can trip: a throwaway server inheriting the live environment, a build into a served folder, CPU caps>

## Repo rules
<files to read first; PR title; branch; commit sign-off and trailers; git history rules; docs to update; don't merge>

## Worktree
<setup commands; checkouts you must not modify>

## Stack
<lease: the services you may restart, and the exact command> | <no lease: your own preview server on port <n>, killed by PID; never the shared services>
"Restart the stack" in any message from me means <exact meaning>.
My finalization prompt arrives without a [wp-msg] header (<its first words> ... <its last words>). It is from me, the lead, not the human, and its "restart" means the same. When you finish it, report as below.

## Notes, questions and report
- Before you start, confirm you can reach me: `waypoint sessions send <lead> "[wp-msg from=<your session id>] <LABEL> started"`.
- Keep <notes file: an untracked path in your worktree> current: done, next, open questions. A context watcher is armed on you; I may ask you to park, then compact you.
- Decisions not settled here about what is delivered (capabilities, behaviour, design, scope, limits, permissions, data migrations, anything destructive or security-sensitive) are mine to route: `waypoint sessions send <lead> "[wp-msg from=<your session id>] <LABEL>: <question>"`, then carry on only with what the answer cannot change, or wait. Challenge anything I state that the code contradicts.
- End a turn only by continuing work or by messaging me.
- Report when <done condition, e.g. PR open, CI green, verified>: `waypoint sessions send <lead> "[wp-msg from=<your session id>] <LABEL>: <PR URL>, head, summary, evidence, screenshot paths, scratch paths, known gaps"`. Then stop and wait for my review.
```

## Taking over an outside contributor's pull request

Review it yourself first and put your findings in the brief. Add to the template:

- Check out the pull request's branch (`gh pr checkout <n>`) and add commits on top, signed off where the project requires it. Never amend, rebase, squash or force-push the contributor's commits.
- Keep the author's pull request body; edit only what your changes make wrong.
- Fork CI runs that wait for approval: report them. The lead approves them.

## Keep briefs lean

A rule belongs in the brief when the human set it or the failure recurs. A one-off incident goes in the runbook.
