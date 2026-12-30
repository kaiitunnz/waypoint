import { searchFieldName } from "./search";
import { SESSION_SEARCH_FIELDS } from "./sessionHistory";
import type { Backend } from "./types";

export interface SearchExample {
  syntax: string;
  description: string;
}

export interface SearchSyntaxGroup {
  title: string;
  examples: SearchExample[];
}

// "a", "a or b", "a, b or c".
function either(names: readonly string[]): string {
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} or ${names[names.length - 1]}` : names.join("");
}

// The session query syntax, as `parseQuery` reads it, with examples that work in the home,
// the switcher and the server's history search. A free word is a substring to the home and
// the server and a looser match to the switcher, and all three read a session's title, repo,
// branch and folder for it; only the first two read its agent and status.
// `agents` are the agent ids of the catalog; its row waits for them.
export function searchSyntax(agents: readonly Backend[]): SearchSyntaxGroup[] {
  const agent: SearchExample[] = agents.length
    ? [{ syntax: `agent:${agents[0]}`, description: `Agent: ${either(agents)}` }]
    : [];
  return [
    {
      title: "Words",
      examples: [
        { syntax: "gateway", description: "In the title, repo, branch or folder" },
        { syntax: '"retry backoff"', description: "These words together, in order" },
        { syntax: "/^fmv2/i", description: "A regular expression" },
      ],
    },
    {
      title: "Filters",
      examples: [
        ...agent,
        { syntax: "repo:flowmesh", description: "Repository" },
        { syntax: "branch:main", description: "Branch" },
        { syntax: "dir:waypoint", description: "Folder" },
        { syntax: "status:active", description: "Status: running, idle, waiting or exited; active is any but exited" },
        { syntax: "title:overhaul", description: "Title only" },
      ],
    },
    {
      title: "Combining",
      examples: [
        { syntax: "repo:waypoint retry", description: "Both: a space means AND" },
        { syntax: "gateway OR retry", description: "Either side" },
      ],
    },
  ];
}

// A `field:` with no value yet, at the end of a query.
const BARE_FIELD = /(^|\s)([a-zA-Z0-9_]+):\s*$/;

// The query with a picked example in it: the example replaces a bare `field:` typed last,
// and otherwise follows what is there.
export function insertExample(query: string, example: string): string {
  const bare = BARE_FIELD.exec(query);
  const kept =
    bare && SESSION_SEARCH_FIELDS.includes(searchFieldName(bare[2]))
      ? query.slice(0, bare.index + bare[1].length)
      : query;
  const before = kept.replace(/\s+$/, "");
  return before ? `${before} ${example}` : example;
}
