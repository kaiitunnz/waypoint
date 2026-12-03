# Runbook

One Markdown file per effort, written for a reader with no memory of it: you, after a compaction. Keep it with the briefs and the archived worker records in one untracked folder of the project.

## Discipline

- Update it on every state change: ruling, spawn, send, report, review, gate, merge, deploy, reap, park, go.
- Keep **one NOW snapshot** at the top and rewrite it. Lasting facts move into the sections below.
- Edit sections in place. Never regenerate the file from memory.
- Rulings quote the human, with the date. A newer ruling marks the one it supersedes. A one-off permission names exactly what it covers.
- Record ids (session, branch, pull request, inbox item, background job), not descriptions.
- After a compaction, re-read the whole file before acting. While parked, take no action.

## Template

````markdown
# <effort>: lead runbook

Lead session: <sid>. Procedure: <absolute path to this skill>/SKILL.md.
Read both after any compaction, restart or machine move.

## NOW (<date time>)
- State: running | waiting on <what> | PARKED
- Workers: <label> <sid>, <branch>, <step of the loop>, lease <what>, watcher <notes file>, backstop <job>
- Waiting on the human: <inbox item: the question>, wait <job>
- Next: <the one next action>

## Setup (confirmed <date>)
- Pace:
- Worker preset(s):
- Merging:
- Human review before merge:
- Deploys and restarts:

## Project slots
- Dev-loop line (verbatim):
- Finalization gate (verbatim):
- Review-loop line for fix rounds (verbatim):
- Checks and CI:
- Git and pull request conventions, merge command:
- Deploy, restart and health check commands:
- Services, ports and who may restart them:
- Worktree setup commands:
- Design rules:
- Scratch folder:

## Rulings (binding)
1. <date>: "<the human's words>" -> <what it means here>

## Queue
1. <item>: <brief file>, <notes>

## Status
| Item | Branch | Worker | PR | Reviewed head | State | Lease |
|---|---|---|---|---|---|---|

## Decisions log
- <date> (lead | human): <decision>, <why>

## Follow-ups
- <found, not yet queued>
````
