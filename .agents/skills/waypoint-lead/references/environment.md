# Shared environment

Rules for you and every worker; a brief carries the ones that apply to it.

## Leases on a shared stack

A stack the human uses daily has a **lease** for each part that restarts on its own (for example backend and frontend). Workers get one only where the setup lets them deploy. The runbook records who holds each.

- Only the holder deploys from its worktree, and it keeps the services working for the human.
- Everyone else tests on their own preview server, on a unique port.
- Each brief says what "restart the stack" means for that worker.
- Before restarting something others use, tell them. Restarting a server that runs sessions can interrupt them: check `waypoint sessions list`.
- A lease lasts until the holder's item is merged and you have redeployed from the main branch.

## The human's things

- Their sessions, presets, schedules and uncommitted work are read-only. In their checkout you write only your records folder and, where you may deploy, fast-forward it.
- Whatever you or a worker launches to test is a throwaway: a small model, a title that says so, deleted afterwards.
- A script that sends input checks its target against its own list first.
- Post no test inbox items: they reach the human's phone.

## Processes

- A throwaway copy of a service started inside a session inherits the session's environment, which may point at the live service and its data. Clear those variables, set its data folder, port and config explicitly, and confirm from its log.
- Kill and wait by recorded PID. A `pgrep -f` wait matches its own shell and never ends.
- A build into the folder a running server serves breaks that server: restart it afterwards.
- A command your harness denies stays denied: report it and ask.

## Waking

Your harness's own background jobs wake you when they finish; add no timer for them. A harness without such jobs uses Waypoint instead: `waypoint sessions wake-on-board <you> --wake-on-inbox` for inbox answers, and a recurring `waypoint schedule message create` to yourself, telling you to check your workers, in place of the backstops, and for inbox items posted from a worker's session, which don't wake you. Delete that message on park.

## Machine

- Temporary files go in a scratch folder on local disk; durable records go in your records folder.
- In a container, `nproc` may report the whole machine. Read the CPU quota (`/sys/fs/cgroup/cpu.max`) and cap parallel jobs.
- A reboot or machine move stops sessions, background jobs and watchers: follow "Compaction and resume" in `SKILL.md`.
