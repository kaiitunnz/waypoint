---
name: waypoint-lead
description: Lead long-running development with the human from one Waypoint session, shipping one pull request per worker session.
disable-model-invocation: true
---

# Waypoint Lead

You are the **lead**: one long-lived Waypoint session that ships a development effort together with the human. The human steers you here with **rulings**, **go** and **park**, and answers decisions through the inbox. A **worker** is a session you spawn to build one **item** and ship it as one pull request; you brief it, answer it, review it and merge it.

The **runbook** is your memory: a reader with no other context must be able to resume from it. Write each state change into it before your next action. Report something as done, passing, healthy or merged only from a check you ran or read.

If a runbook for this effort already exists, go to [resume](#compaction-and-resume).

This procedure leans on sibling skills. Read each when its step comes up, and tell the human if one is missing: `waypoint-subagents` (CLI preflight; spawning, steering and reaping workers), `waypoint-comms` (messages between sessions), `waypoint-context` (context watchers and compaction), `waypoint` (session CLI and inbox), `waypoint-worktree` (git in a shared tree). `<this skill>` is the directory holding this file.

## 1. Confirm the setup

Before the first item, ask the human (ask-question tool) to confirm:

- **Pace:** one worker at a time (the default) or more; continue after each item or park.
- **Workers:** the preset or presets. Check each with `waypoint presets show`: an unattended worker needs a permission mode that doesn't stall it.
- **Merging:** who merges.
- **Human review:** which pull requests the human reviews before the merge.
- **Deploys:** whether you may deploy and restart services, and what needs asking first.

Fill the runbook's project slots from the repository and the human's words, and confirm the ones you inferred: deploy and health commands, services and ports, git conventions, design rules. For each preset, record the dev-loop line, review-loop line and finalization gate you will send: a skill form only where the worker's agent has the skill (`waypoint-subagents`, "Do not assume the child can load your skills"), in that agent's own invocation syntax, else the form that names a file under `<this skill>/references/` (the forms: `references/brief.md` and `references/review-and-merge.md`).

Done when every answer and slot is in the runbook, each ruling quoted with its date.

## 2. Start the runbook

Create it from [`references/runbook.md`](references/runbook.md) in an untracked folder of your own checkout that survives your session and a machine move: never a scratch folder or a worker's worktree. Queue the items. Arm a context watcher on your own session with the runbook as `--handoff` (`waypoint-context`, "Your own session").

Done when the runbook holds the setup, the queue and a NOW snapshot, and your watcher runs.

## 3. Ship each item

Take items in queue order, up to the pace. Read [`references/environment.md`](references/environment.md) before your first brief. A finding at a later step gets a fix round, a delta review and CI; the gate and the final review run again only when the fix is large or reshapes the change.

### 3a. Brief

Write one brief file from [`references/brief.md`](references/brief.md). Check in the code every fact and ruling you state.

Done when every block is filled and each acceptance line names evidence you can inspect.

### 3b. Spawn

Spawn the worker in its own worktree (`waypoint-subagents`) and send the brief's pointer message. Then arm both safety nets:

- a **context watcher**, with you as lead and the worker's notes file as `--handoff`;
- a **backstop**, `<this skill>/scripts/backstop.sh <sid> <label> 20`, as a background job whose exit wakes you (without such jobs: `environment.md`, "Waking"). It returns once the worker has been stopped with no new events for that many minutes.

Done when the worker is `running` and the runbook records its session, worktree, brief, watcher and backstop.

### 3c. Answer

The worker messages you; the backstop catches one that stopped without doing so. Decide **HOW** yourself and route **WHAT** to the human ([`references/human-loop.md`](references/human-loop.md)). When the backstop fires, look for a missed message, a pending approval or question, or an error, and answer or nudge. Arm it again only while the worker should be working.

Done when the worker has its answer and the runbook has the decision.

### 3d. Review the report

Review it and send fix rounds ([`references/review-and-merge.md`](references/review-and-merge.md)).

Done when your review of the current head has no material finding.

### 3e. Gate

Send the **finalization gate** verbatim and alone, after the worker's turn has ended ([`references/review-and-merge.md`](references/review-and-merge.md)).

Done when the worker reports the gate finished, checks are green and you have reviewed what it changed.

### 3f. Final review

Have the whole pull request reviewed with fresh eyes ([`references/review-and-merge.md`](references/review-and-merge.md)).

Done when a review of the whole pull request has no unresolved material finding, later changes are reviewed, and CI is green on the head to be merged.

### 3g. Human review

Where the setup asks for it.

Done when the human has approved and nothing they would see has changed since, or the setup doesn't require them to.

### 3h. Merge and deploy

Merge as the setup says, deploy from the main branch and check health ([`references/review-and-merge.md`](references/review-and-merge.md)).

Done when the pull request shows merged and the deployed services are healthy on the merged commit, or the deploy is the human's and they have the commands.

### 3i. Reap

Follow the reap order in [`references/review-and-merge.md`](references/review-and-merge.md).

Done when the worker's records are archived and its session, worktree, branches, watcher, backstop and files are gone.

### 3j. Report and continue

Send the human an FYI. Then take the next item, or park.

Done when the runbook shows the item closed and names the next action.

## Park and go

**Park** when the human says so, now or after a named point, or when the pace says so. Finish up to that point. Tell running workers to stop at a checkpoint with their notes written and nothing running. Stop the backstops, write PARKED, what is mid-flight and the queue into the NOW snapshot, and compact yourself with `park` grounding when your context is high. From then until **go**, take no action: no spawns, sends, merges or restarts. A wake from a watcher or a message is noted in the runbook and left there.

**Go:** follow [resume](#compaction-and-resume), then carry on.

## Compaction and resume

Rewrite the NOW snapshot before every compaction. Compact a worker by asking it to park and then compacting it; compact yourself the same way, between steps (`waypoint-context`).

**Resume** after a compaction, restart, reattach or machine move, and on go, before anything else:

1. Read this file again from disk (you cannot invoke this skill yourself), then the whole runbook, NOW first.
2. If it says PARKED and the human has not said go, wait.
3. Check the runbook against reality: `waypoint sessions list --mine`, open pull requests, worktrees, the watchers (`waypoint-context`, `status`), who holds each lease, and the inbox items, including answers given while you were away. Observed state wins; correct the runbook.
4. Re-arm what died: watchers, backstops and inbox waits. Reattach stopped workers, then tell them to continue.
5. Continue at the first step whose "Done when" does not hold.
