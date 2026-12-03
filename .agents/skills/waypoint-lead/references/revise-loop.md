# Revise loop

Review a change cold, fix what is real and prove it still passes. For an agent without `/loop-revise`; its [review checklist](#review-checklist) also serves a final reviewer without `/review-diff`.

## Loop

1. **Review.** A fresh-context subagent reads the whole diff against the fetched base (committed, uncommitted and untracked), briefed with the change's purpose and the decision log, not your list of changes. For a large change, run one reviewer per checklist group. Asked to cover only a fix round, review that round's diff.
2. **Address.** Confirm each finding, then fix it or push back with a reason. After a fix, read every reference to what you touched and update what it made stale. A finding that would reverse a decision of the lead or the human stays unapplied: report it.
3. **Verify, commit and push.**
4. **Review the delta** of this round's fixes with a new reviewer. Repeat from 2 until a round brings no material fix. When a resolved finding returns, or reviews contradict each other, stop and report.
5. **Final verify:** the project's full checks on the final head.

Without subagents, review inline from a fresh read of the diff, and say so in your report.

## Review checklist

A reviewer reads and reports; it changes nothing.

- **Correctness:** logic and boundaries; error paths; races; changed contracts and their callers; security at trust boundaries; cost on hot paths; leftovers.
- **Design:** placement beside peers; signatures (unused or test-only parameters, the meaning of an absent value); reuse of existing seams; naming; project conventions; comments that restate or narrate; premature abstraction; user-facing text that exposes internals.
- **Tests and docs:** tests that would fail without the change; coverage of new behaviour; the project's test layout; docs updated, accurate and pitched at their reader.

Confirm each finding against the code before reporting it. List findings most severe first, each with `file:line`, a failing scenario and a fix, tagged material or optional. End with Looks good, Needs changes or Major rework.
