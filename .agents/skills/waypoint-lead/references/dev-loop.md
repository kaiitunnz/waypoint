# Dev loop

For a worker without `/loop-dev`: take one item from brief to pull request. A turn ends only with more work under way or a message to the lead.

## 1. Plan

- Restate the goal and acceptance. Read the project's instruction files (`AGENTS.md`, `CONTRIBUTING.md`).
- Explore only as far as the plan needs.
- Write the plan to an untracked file in your worktree: goals, steps, files, how you will verify, and a decision log (each decision, why, whose).
- Have a fresh-context subagent critique that file for material problems, and revise until a review finds none. Without subagents, re-read the file from disk and review it cold.

Done when the plan has no open material problem.

## 2. Branch

Follow the brief and the project's branch convention. Never build on the default branch.

## 3. Implement

- Commit each logical unit, with the project's message style and sign-off. Add commits; never amend, rebase or force-push.
- Run the project's declared checks after each chunk. Add tests that fail without your change.

Done when every check passes and each acceptance line has its evidence.

## 4. Ship

Push, and open the pull request in the style of recently merged ones. Then run [`revise-loop.md`](revise-loop.md), and fix CI until it is green.

Done when the pull request is reviewed and CI is green. Report as the brief says.
