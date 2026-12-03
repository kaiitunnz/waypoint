// How long "Go to file" waits after the last keystroke before it asks the server.
export const FIND_DEBOUNCE_MS = 150;

export type FindKeyAction =
  | { type: "move"; index: number }
  | { type: "pick"; index: number }
  | { type: "clear" };

// What a key does in the "Go to file" field over `count` results with `active` highlighted, or null
// for any other key. A caller consumes the key (preventDefault) whenever this is not null: an
// Escape that clears the query must not also close the panel it sits in.
export function findKeyAction(key: string, active: number, count: number): FindKeyAction | null {
  switch (key) {
    case "ArrowDown":
      return { type: "move", index: Math.max(0, Math.min(active + 1, count - 1)) };
    case "ArrowUp":
      return { type: "move", index: Math.max(active - 1, 0) };
    case "Enter":
      return { type: "pick", index: active };
    case "Escape":
      return { type: "clear" };
    default:
      return null;
  }
}

export interface MatchRun {
  text: string;
  hit: boolean;
}

// `text` cut into the runs a result shows: the characters of the query's greedy subsequence
// (case-insensitive, in order) are hits, the rest plain.
export function subsequenceRuns(text: string, query: string): MatchRun[] {
  if (!query) return [{ text, hit: false }];
  const needle = query.toLowerCase();
  const lowered = text.toLowerCase();
  const runs: MatchRun[] = [];
  let at = 0;
  let current = "";
  let currentHit = false;
  const flush = () => {
    if (current) runs.push({ text: current, hit: currentHit });
    current = "";
  };
  for (let i = 0; i < text.length; i += 1) {
    const hit = at < needle.length && lowered[i] === needle[at];
    if (hit) at += 1;
    if (hit !== currentHit) {
      flush();
      currentHit = hit;
    }
    current += text[i];
  }
  flush();
  return runs;
}
