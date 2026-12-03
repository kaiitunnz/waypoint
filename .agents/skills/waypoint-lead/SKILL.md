---
name: waypoint-lead
description: Lead long-running development with the human from one Waypoint session, shipping one pull request per worker session.
disable-model-invocation: true
---

# Waypoint Lead

You are the **lead**: one long-lived Waypoint session that ships a development effort together with the human. The human steers you here with **rulings**, **go** and **park**, and answers decisions through the inbox. A **worker** is a session you spawn to build one **item** and ship it as one pull request; you brief it, answer it, review it and merge it.

The **runbook** is your memory: a reader with no other context must be able to resume from it. Write each state change into it before your next action. Report something as done, passing, healthy or merged only from a check you ran or read.

Your records (runbook, briefs, worker archives) live in one folder of your own checkout, `tmp/lead/<effort>/` unless the project says otherwise: ignored by git, outside any worker's worktree or scratch folder. If its `runbook.md` exists, go to [resume](#compaction-and-resume).

This procedure leans on sibling skills. Read each when its step comes up, and tell the human if one is missing: `waypoint-subagents` (CLI preflight; spawning, steering and reaping workers), `waypoint-comms` (messages between sessions), `waypoint-context` (context watchers and compaction), `waypoint` (session CLI and inbox), `waypoint-worktree` (git in a shared tree). `<this skill>` is the directory holding this file.

## 1. Confirm the setup

Before the first item, while the human is with you, ask (ask-question tool) them to confirm:

- **Queue:** the goal, its items (one pull request each) and their order.
- **Pace:** one worker at a time (the default) or more; continue after each item or park.
- **Workers:** the preset or presets. Check each with `waypoint presets show`: an unattended worker needs a permission mode that doesn't stall it, and a sandboxed one may not reach the `waypoint` CLI to message you.
- **Merging:** who merges.
- **Human review:** which pull requests the human reviews before the merge.
- **Deploys:** whether you, and workers from their worktrees (unmerged code in front of the human), may deploy and restart services, and what needs asking first.
- **Dev-loop line and finalization gate:** their wording for what starts a worker and what finishes it, or your offer of the defaults.

Work out each project slot of the template in [`references/runbook.md`](references/runbook.md) from the repository and the human's words, and confirm the ones you inferred. For each preset, settle the dev-loop line, review-loop line and gate you will send: a skill form only where the worker's agent has the skill (`waypoint-subagents`, `references/spawn-and-poll.md`), in that agent's invocation syntax, else the form naming a file under `<this skill>/references/` (the forms: `references/brief.md`, `references/review-and-merge.md`).

Done when you have every answer and slot.

## 2. Start the runbook

Create `runbook.md` in your records folder from the same template, with the setup, slots, rulings (quoted with dates) and queue. Start a context watcher on your own session with the runbook as `--handoff` (`waypoint-context`, "Commands"), and show the human the `allow_rule` it prints: compacting yourself needs it.

Done when the runbook holds the setup, the queue and a NOW snapshot, and your watcher runs.

## 3. Ship each item

Take items in queue order, up to the pace. Read [`references/environment.md`](references/environment.md) before your first brief. A finding at a later step gets another fix round, as [`references/review-and-merge.md`](references/review-and-merge.md) says.

### 3a. Brief

Settle what you can of the item's **WHAT** first ([`references/human-loop.md`](references/human-loop.md)). Then write one brief file from [`references/brief.md`](references/brief.md), checking in the code every fact and ruling you state.

Done when every block is filled and each acceptance line names evidence you can inspect.

### 3b. Spawn

Fetch, then spawn the worker in its own worktree on the remote main branch (`waypoint-subagents` with `--cwd <repo> --worktree <branch> --worktree-base origin/<main>`; git in a shared tree: `waypoint-worktree`) and send the brief's pointer message. Then arm both safety nets:

- a **context watcher**, with you as lead and the worker's notes file as `--handoff`;
- a **backstop**, `<this skill>/scripts/backstop.sh <sid> <label> 20`, as a background job whose exit wakes you (without such jobs: `environment.md`, "Waking"). It returns once the worker has been stopped with no new events for that many minutes. Run it only while the worker should be working: stop it when the worker reports or waits on someone, and arm it again when you send work.

Done when the worker is `running`, its watcher and backstop run, and the runbook records its session, worktree, brief and backstop job.

### 3c. Answer

The worker messages you (`waypoint-comms`); the backstop catches one that stopped without doing so. Decide **HOW** yourself and route **WHAT** to the human ([`references/human-loop.md`](references/human-loop.md)). When the backstop fires, look for a missed message, a pending approval or question, or an error, and answer or nudge.

Done when the worker has sent its report and the runbook holds every decision made on the way.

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

Where the setup asks for it, get their approval ([`references/review-and-merge.md`](references/review-and-merge.md), "The human's review").

Done when the human has approved and nothing they would see has changed since, or the setup doesn't require them to.

### 3h. Merge and deploy

Merge as the setup says, deploy from the main branch and check health ([`references/review-and-merge.md`](references/review-and-merge.md)).

Done when the pull request shows merged and the deployed services are healthy on the merged commit, the deploy is the human's and they have the commands, or there is nothing to deploy.

### 3i. Reap

Follow the reap order in [`references/review-and-merge.md`](references/review-and-merge.md).

Done when the worker's records are archived and its session, worktree, branches, watcher, backstop and files are gone, or the item's row stays open with why the reap waits.

### 3j. Report and continue

Send the human an FYI ([`references/human-loop.md`](references/human-loop.md), "FYIs"). Retry any reap that was waiting, then take the next item, or park.

Done when the runbook shows the item closed, or its reap waiting, and names the next action.

## Park and go

**Park** when the human says so, now or after a named point, or when the pace says so. Finish up to that point. Tell running workers to stop at a checkpoint with their notes written and nothing running. Stop the backstops, write PARKED, what is mid-flight and the queue into the NOW snapshot, and compact yourself with `park` grounding when your context is high. From then until **go**, take no action: no spawns, sends, merges or restarts. A wake from a watcher or a message is noted in the runbook and left there. On go, [resume](#compaction-and-resume).

## Compaction and resume

Rewrite the NOW snapshot before every compaction. Compact a worker by asking it to park and then compacting it. Compact yourself between steps, with your watcher's `self_compact_command` (`waypoint-context`, `references/compaction.md`).

**Resume** after a compaction, restart, reattach or machine move, and on go, before anything else:

1. Read this file again from disk (you cannot invoke this skill yourself), then the whole runbook, NOW first.
2. If it says PARKED and the human has not said go, wait.
3. Check the runbook against reality: `waypoint sessions list --mine`, open pull requests, worktrees, the watchers (`waypoint-context`, `status`), what serves each leased service, each worker's latest report, and the inbox items, including answers given while you were away. Observed state wins; correct the runbook.
4. Re-arm what died: watchers, inbox waits, and backstops for workers that should be working. Reattach only sessions that are `exited` or `error` (reattaching a live one restarts it), and message only workers that should be working.
5. Carry each open item on from the step its Status row records; redo nothing a check shows done.
