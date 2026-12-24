import { ApiError, type WorkspaceFindMatch } from "../api";
import { highlightRuns } from "../fuzzy";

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
  return highlightRuns(text, subsequencePositions(text, query)).map(({ hit, value }) => ({ text: value, hit }));
}

export interface FindAnswer {
  query: string;
  // The listing of ignored files current when it was asked for.
  listing: string;
  matches: readonly WorkspaceFindMatch[];
  truncated: boolean;
}

export interface IgnoredAnswer extends FindAnswer {
  capped: boolean;
  // Why there are none: the search failed, or the server has none to ask.
  failure: "error" | "unsupported" | null;
}

// "Go to file" asks for the normal matches and the ignored ones apart, and they answer in any
// order. An ignored answer never shows before its normal one, so the second group never shows above
// results still to come.
export interface FindState {
  answer: FindAnswer | null;
  // For the query of `answer`, or the last one while that is out.
  ignored: IgnoredAnswer | null;
  // An ignored answer that arrived before its normal one.
  held: IgnoredAnswer | null;
  error: string | null;
  // The highlighted row, counted over both groups.
  active: number;
  // Counts the highlight's keyboard moves, which the list scrolls after.
  moveSeq: number;
}

export type FindEvent =
  | { type: "answer"; answer: FindAnswer }
  | { type: "error"; message: string }
  | { type: "ignored"; answer: IgnoredAnswer }
  | { type: "move"; index: number }
  | { type: "reset" };

export const INITIAL_FIND_STATE: FindState = {
  answer: null,
  ignored: null,
  held: null,
  error: null,
  active: 0,
  moveSeq: 0,
};

// The ignored matches the normal ones don't already list: the two are read at different times.
function ignoredRows(answer: FindAnswer, ignored: IgnoredAnswer): readonly WorkspaceFindMatch[] {
  const listed = new Set(answer.matches.map((match) => match.path));
  return ignored.matches.filter((match) => !listed.has(match.path));
}

function allRows(answer: FindAnswer | null, ignored: IgnoredAnswer | null): readonly WorkspaceFindMatch[] {
  if (!answer) return [];
  return ignored ? [...answer.matches, ...ignoredRows(answer, ignored)] : answer.matches;
}

// Why an ask for ignored files has no answer: a 404 is a server without that search.
export function ignoredFailure(error: unknown): NonNullable<IgnoredAnswer["failure"]> {
  return error instanceof ApiError && error.status === 404 ? "unsupported" : "error";
}

// Runs the two asks of one query. While the files are being listed they run together. Once they are
// `listed`, asking costs only a ranking, which would slow the normal answer beside it, so it goes
// second: its group waits for that answer in any case.
export function runFindAsks(askMatches: () => Promise<void>, askIgnored: () => void, listed: boolean): void {
  if (listed) void askMatches().then(askIgnored);
  else {
    void askMatches();
    askIgnored();
  }
}

// How often the panel that holds a search has come on screen.
export interface PanelOpenings {
  active: boolean;
  count: number;
}

export function trackOpenings(seen: PanelOpenings, active: boolean): PanelOpenings {
  return seen.active === active ? seen : { active, count: seen.count + (active ? 1 : 0) };
}

export function findReducer(state: FindState, event: FindEvent): FindState {
  switch (event.type) {
    case "answer": {
      const { query } = event.answer;
      // The last group stays up until its successor arrives, as the previous matches do. Not above
      // an empty list, where its first row would be highlighted and then change, nor once the files
      // are being listed again, which takes seconds.
      const last = event.answer.matches.length > 0 && state.ignored?.listing === event.answer.listing ? state.ignored : null;
      const ignored = state.held?.query === query ? state.held : state.ignored?.query === query ? state.ignored : last;
      return { ...state, answer: event.answer, ignored, held: null, error: null, active: 0 };
    }
    case "error":
      return { ...state, answer: null, ignored: null, held: null, error: event.message, active: 0 };
    case "ignored": {
      const { answer, ignored, active } = state;
      if (answer?.query !== event.answer.query) return { ...state, held: event.answer };
      // A failed refresh keeps what the last one found.
      if (event.answer.failure && ignored?.query === answer.query && !ignored.failure) return state;
      // The highlight moves only off an ignored row the new answer lists elsewhere or not at all.
      if (active < answer.matches.length) return { ...state, ignored: event.answer };
      const rows = allRows(answer, event.answer);
      const path = allRows(answer, ignored)[active]?.path;
      const found = rows.findIndex((row) => row.path === path);
      return { ...state, ignored: event.answer, active: found >= 0 ? found : Math.max(0, Math.min(active, rows.length - 1)) };
    }
    case "move":
      return { ...state, active: event.index, moveSeq: state.moveSeq + 1 };
    case "reset":
      return { ...INITIAL_FIND_STATE, moveSeq: state.moveSeq };
  }
}

export interface IgnoredGroup {
  matches: readonly WorkspaceFindMatch[];
  loading: boolean;
  truncated: boolean;
  capped: boolean;
  failed: boolean;
}

export interface FindView {
  // Every row in order, the normal matches first: what Up, Down and Enter cross.
  rows: readonly WorkspaceFindMatch[];
  matches: readonly WorkspaceFindMatch[];
  // None where there is nothing to say about ignored files.
  ignored: IgnoredGroup | null;
  // What stands in place of the list: the search failed, has yet to answer, or both groups came back
  // empty.
  status: "error" | "searching" | "empty" | null;
}

export function findView({ answer, ignored, error }: FindState, loading: boolean): FindView {
  const rows = allRows(answer, ignored);
  const matches = answer?.matches ?? [];
  const found = rows.slice(matches.length);
  let group: IgnoredGroup | null = null;
  if (answer) {
    group = {
      matches: found,
      loading: !ignored,
      truncated: ignored?.truncated ?? false,
      capped: ignored?.capped ?? false,
      failed: ignored?.failure === "error",
    };
    if (!group.loading && found.length === 0 && !group.capped && !group.failed) group = null;
  }
  let status: FindView["status"] = null;
  if (error) status = "error";
  else if (rows.length === 0 && (loading || !answer)) status = "searching";
  else if (rows.length === 0 && ignored) status = "empty";
  return { rows, matches, ignored: status === "searching" || status === "error" ? null : group, status };
}

// The line under the ignored group, if it has one. `truncatedNote` is the app's wording for a list
// cut to the best matches.
export function ignoredNote(group: IgnoredGroup, truncatedNote: string): string | null {
  if (group.loading) return "Searching…";
  if (group.failed) return "Couldn’t search ignored files";
  if (group.capped) return "Not all ignored files were searched";
  return group.truncated ? truncatedNote : null;
}
