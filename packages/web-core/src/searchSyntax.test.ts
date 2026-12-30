import { describe, expect, it } from "vitest";

import fixtures from "./searchSyntax.fixtures.json";
import { matchesQuery, parseQuery } from "./search";
import { SESSION_SEARCH_FIELDS } from "./sessionHistory";
import { searchSessions } from "./sessionSections";
import { insertExample, searchSyntax } from "./searchSyntax";
import { rankSessionsForSwitcher } from "./switcher";
import type { SessionRecord } from "./types";

// Shared with backend/tests/test_session_history.py, which holds the server's search to them.
const AGENTS: string[] = fixtures.agents;
const sessions = fixtures.sessions.map(
  (session) => ({ last_event_at: "2026-11-25T10:00:00Z", ...session }) as SessionRecord,
);
// What each example finds among them, exited sessions included.
const FOUND: Record<string, string[]> = fixtures.examples;

const examples = searchSyntax(AGENTS).flatMap((group) => group.examples);
const sorted = (found: SessionRecord[]) => found.map((s) => s.id).sort();

describe("searchSyntax", () => {
  it("groups Words, Filters and Combining", () => {
    expect(searchSyntax(AGENTS).map((group) => group.title)).toEqual(["Words", "Filters", "Combining"]);
    expect(examples.map((e) => e.syntax).sort()).toEqual(Object.keys(FOUND).sort());
  });

  it.each(examples.map((e) => e.syntax))("%s finds its sessions, however it is searched", (syntax) => {
    const groups = parseQuery(syntax);
    expect(groups.length).toBeGreaterThan(0);

    const expected = [...FOUND[syntax]].sort();
    expect(sorted(sessions.filter((s) => matchesQuery(s, groups, SESSION_SEARCH_FIELDS)))).toEqual(expected);

    const home = searchSessions(sessions, syntax);
    expect(sorted([...home.lead, ...home.rest])).toEqual(expected);

    const switcher = rankSessionsForSwitcher(sessions, new Set(), syntax);
    expect(sorted(switcher.map((entry) => entry.session))).toEqual(expected);
  });

  it("names the catalog's agents, and leaves their row out until it has them", () => {
    const agentRow = (agents: string[]) =>
      searchSyntax(agents)
        .flatMap((group) => group.examples)
        .find((e) => e.syntax.startsWith("agent:"));
    expect(agentRow(AGENTS)).toEqual({ syntax: "agent:claude_code", description: "Agent: claude_code, codex or opencode" });
    expect(agentRow(["codex", "acme"])).toEqual({ syntax: "agent:codex", description: "Agent: codex or acme" });
    expect(agentRow(["acme"])).toEqual({ syntax: "agent:acme", description: "Agent: acme" });
    expect(agentRow([])).toBeUndefined();
  });
});

describe("insertExample", () => {
  it.each([
    ["", "gateway", "gateway"],
    ["   ", "gateway", "gateway"],
    ["retry", "repo:flowmesh", "retry repo:flowmesh"],
    ["retry ", "repo:flowmesh", "retry repo:flowmesh"],
    ["agent:codex OR ", "agent:opencode", "agent:codex OR agent:opencode"],
    ["agent:codex", "repo:flowmesh", "agent:codex repo:flowmesh"],
  ])("adds to %o: %s", (query, example, result) => {
    expect(insertExample(query, example)).toBe(result);
  });

  it.each([
    ["agent:", "agent:claude_code", "agent:claude_code"],
    ["retry Agent: ", "agent:claude_code", "retry agent:claude_code"],
    ["dir:", "gateway", "gateway"],
    ["title:x repo:", '"retry backoff"', 'title:x "retry backoff"'],
    ["status:", "status:active", "status:active"],
  ])("replaces a bare field typed last in %o", (query, example, result) => {
    expect(insertExample(query, example)).toBe(result);
  });

  it("keeps a word that ends in a colon but names no field", () => {
    expect(insertExample("subagent:", "gateway")).toBe("subagent: gateway");
  });
});
