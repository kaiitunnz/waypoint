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

// The indexes in `text` of the query's greedy subsequence (case-insensitive, in order): the
// characters a result shows as matched. A query that does not match through marks only the part
// that did.
export function subsequencePositions(text: string, query: string): number[] {
  const needle = query.toLowerCase();
  const lowered = text.toLowerCase();
  const positions: number[] = [];
  for (let i = 0; i < text.length && positions.length < needle.length; i += 1) {
    if (lowered[i] === needle[positions.length]) positions.push(i);
  }
  return positions;
}

// `text` cut into the runs a result shows: the matched characters are hits, the rest plain.
export function subsequenceRuns(text: string, query: string): MatchRun[] {
  if (!query) return [{ text, hit: false }];
  const hits = new Set(subsequencePositions(text, query));
  const runs: MatchRun[] = [];
  for (let i = 0; i < text.length; i += 1) {
    const hit = hits.has(i);
    const last = runs[runs.length - 1];
    if (last && last.hit === hit) last.text += text[i];
    else runs.push({ text: text[i], hit });
  }
  return runs;
}
