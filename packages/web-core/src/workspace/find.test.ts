import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, fetchWorkspaceFindIgnored } from "../api";
import {
  findKeyAction,
  findReducer,
  findView,
  ignoredFailure,
  ignoredNote,
  INITIAL_FIND_STATE,
  runFindAsks,
  subsequencePositions,
  subsequenceRuns,
  trackOpenings,
  type FindEvent,
  type FindState,
  type IgnoredAnswer,
} from "./find";

describe("findKeyAction", () => {
  it("moves down and up within the results", () => {
    expect(findKeyAction("ArrowDown", 0, 3)).toEqual({ type: "move", index: 1 });
    expect(findKeyAction("ArrowDown", 2, 3)).toEqual({ type: "move", index: 2 });
    expect(findKeyAction("ArrowUp", 2, 3)).toEqual({ type: "move", index: 1 });
    expect(findKeyAction("ArrowUp", 0, 3)).toEqual({ type: "move", index: 0 });
  });

  it("stays on the first row over no results", () => {
    expect(findKeyAction("ArrowDown", 0, 0)).toEqual({ type: "move", index: 0 });
  });

  it("picks the active row on Enter and clears on Escape", () => {
    expect(findKeyAction("Enter", 2, 5)).toEqual({ type: "pick", index: 2 });
    expect(findKeyAction("Escape", 0, 0)).toEqual({ type: "clear" });
  });

  it("leaves every other key alone", () => {
    expect(findKeyAction("a", 0, 3)).toBeNull();
    expect(findKeyAction("Tab", 0, 3)).toBeNull();
  });
});

describe("subsequenceRuns", () => {
  it("marks the greedy subsequence, case-insensitively", () => {
    expect(subsequenceRuns("runtime.py", "rtp")).toEqual([
      { text: "r", hit: true },
      { text: "un", hit: false },
      { text: "t", hit: true },
      { text: "ime.", hit: false },
      { text: "p", hit: true },
      { text: "y", hit: false },
    ]);
    expect(subsequenceRuns("Runtime", "RT")).toEqual([
      { text: "R", hit: true },
      { text: "un", hit: false },
      { text: "t", hit: true },
      { text: "ime", hit: false },
    ]);
  });

  it("joins neighbouring hits into one run", () => {
    expect(subsequenceRuns("runtime", "run")).toEqual([
      { text: "run", hit: true },
      { text: "time", hit: false },
    ]);
  });

  it("is plain text for an empty query or one that does not match through", () => {
    expect(subsequenceRuns("runtime", "")).toEqual([{ text: "runtime", hit: false }]);
    expect(subsequenceRuns("abc", "xyz")).toEqual([{ text: "abc", hit: false }]);
  });

  it("marks only the part of a query that matched in order", () => {
    expect(subsequenceRuns("abc", "azc")).toEqual([
      { text: "a", hit: true },
      { text: "bc", hit: false },
    ]);
  });
});

describe("subsequencePositions", () => {
  it("lists where the greedy subsequence matched", () => {
    expect(subsequencePositions("runtime.py", "rtp")).toEqual([0, 3, 8]);
    expect(subsequencePositions("Runtime", "RT")).toEqual([0, 3]);
    expect(subsequencePositions("abc", "azc")).toEqual([0]);
    expect(subsequencePositions("abc", "")).toEqual([]);
  });
});

const rows = (...paths: string[]) => paths.map((path) => ({ path, kind: "file" as const }));
const answer = (query: string, ...paths: string[]): FindEvent => ({ type: "answer", answer: { query, listing: "l1", matches: rows(...paths), truncated: false } });
const ignored = (query: string, paths: string[], extra: Partial<IgnoredAnswer> = {}): FindEvent => ({
  type: "ignored",
  answer: { query, listing: "l1", matches: rows(...paths), truncated: false, capped: false, failure: null, ...extra },
});
const run = (...events: FindEvent[]) => events.reduce(findReducer, INITIAL_FIND_STATE);
const view = (state: FindState, loading = false) => findView(state, loading);
const paths = (list: readonly { path: string }[]) => list.map((row) => row.path);
const highlighted = (state: FindState) => view(state).rows[state.active]?.path;

describe("findReducer", () => {
  it("adds the ignored group below the normal matches without moving the highlight", () => {
    const before = run(answer("a", "one", "two"), { type: "move", index: 1 });
    const after = findReducer(before, ignored("a", ["tmp/a"]));

    expect(paths(view(before).rows)).toEqual(["one", "two"]);
    expect(paths(view(after).rows)).toEqual(["one", "two", "tmp/a"]);
    expect(highlighted(after)).toBe("two");
  });

  it("holds an ignored answer that arrives before its normal one", () => {
    const early = run(answer("a", "one"), ignored("ab", ["tmp/ab"]));

    expect(paths(view(early, true).rows)).toEqual(["one"]);
    expect(paths(view(findReducer(early, answer("ab", "two"))).rows)).toEqual(["two", "tmp/ab"]);
  });

  it("forgets a held answer once another query's normal one arrives", () => {
    const state = run(ignored("ab", ["tmp/old"]), answer("a", "one"), answer("ab", "two"));

    expect(paths(view(state).rows)).toEqual(["two"]);
  });

  it("keeps the last group under new normal matches until its successor arrives", () => {
    const state = run(answer("a", "one"), ignored("a", ["tmp/a"]), answer("ab", "two"));

    expect(paths(view(state).rows)).toEqual(["two", "tmp/a"]);
    expect(highlighted(state)).toBe("two");
    expect(paths(view(findReducer(state, ignored("ab", ["tmp/ab"]))).rows)).toEqual(["two", "tmp/ab"]);
    expect(paths(view(findReducer(state, ignored("ab", [], { failure: "error" }))).rows)).toEqual(["two"]);
  });

  it("drops the group of an earlier query above an empty list", () => {
    const state = run(answer("a", "one"), ignored("a", ["tmp/a"]), answer("ab"));

    expect(view(state)).toMatchObject({ rows: [], ignored: { loading: true } });
  });

  it("keeps the group through a refresh of the same query", () => {
    const refreshed: FindEvent = { type: "answer", answer: { query: "a", listing: "l2", matches: rows("one", "new"), truncated: false } };
    const state = run(answer("a", "one"), ignored("a", ["tmp/a"]), refreshed);

    expect(paths(view(state).rows)).toEqual(["one", "new", "tmp/a"]);
  });

  it("keeps the highlight on its ignored file when a refresh lists more", () => {
    const state = run(answer("a", "one"), ignored("a", ["tmp/a", "tmp/b"]), { type: "move", index: 2 });

    expect(highlighted(findReducer(state, ignored("a", ["tmp/new", "tmp/a", "tmp/b"])))).toBe("tmp/b");
  });

  it("clamps the highlight when its ignored file is gone", () => {
    const state = run(answer("a", "one"), ignored("a", ["tmp/a", "tmp/b", "tmp/c"]), { type: "move", index: 3 });
    const gone = findReducer(state, ignored("a", ["tmp/a"]));

    expect(gone.active).toBe(1);
    expect(highlighted(gone)).toBe("tmp/a");
  });

  it("counts keyboard moves of the highlight, and no answer", () => {
    const moved = run(answer("a", "one", "two"), { type: "move", index: 1 }, { type: "move", index: 0 });

    expect(moved.moveSeq).toBe(2);
    expect(run(answer("a", "one"), ignored("a", ["tmp/a"])).moveSeq).toBe(0);
    expect(findReducer(moved, answer("ab", "three")).moveSeq).toBe(2);
  });

  it("starts the highlight over on every normal answer", () => {
    const state = run(answer("a", "one", "two"), { type: "move", index: 1 }, answer("ab", "three", "four"));

    expect(highlighted(state)).toBe("three");
  });

  it("clears an error once the search recovers", () => {
    const state = run({ type: "error", message: "boom" }, answer("a", "one"));

    expect(view(state)).toMatchObject({ status: null });
    expect(state.error).toBeNull();
  });

  it("drops the last group once the files are being listed again", () => {
    const later: FindEvent = { type: "answer", answer: { query: "ab", listing: "l2", matches: rows("two"), truncated: false } };
    const state = run(answer("a", "one"), ignored("a", ["tmp/a"]), later);

    expect(paths(view(state).rows)).toEqual(["two"]);
    expect(view(state).ignored).toMatchObject({ loading: true });
  });

  it("highlights the first ignored match when there is no normal one", () => {
    const state = run(answer("a"), ignored("a", ["tmp/a"]));

    expect(highlighted(state)).toBe("tmp/a");
  });

  it("leaves out an ignored match the normal ones list", () => {
    const state = run(answer("a", "one"), ignored("a", ["one", "tmp/a"]));

    expect(paths(view(state).rows)).toEqual(["one", "tmp/a"]);
  });

  it("keeps the last ignored answer when a refresh fails", () => {
    const state = run(answer("a", "one"), ignored("a", ["tmp/a"]), ignored("a", [], { failure: "error" }));

    expect(paths(view(state).rows)).toEqual(["one", "tmp/a"]);
  });

  it("shows no groups when the normal search fails", () => {
    const state = run(ignored("a", ["tmp/a"]), { type: "error", message: "boom" });

    expect(view(state)).toMatchObject({ status: "error", rows: [], ignored: null });
    expect(view(findReducer(state, ignored("a", ["tmp/a"]))).rows).toEqual([]);
  });

  it("forgets everything when the query empties", () => {
    const state = run(answer("a", "one"), ignored("a", ["tmp/a"]), { type: "move", index: 1 }, ignored("ab", ["tmp/ab"]), { type: "reset" });

    expect(state).toEqual(INITIAL_FIND_STATE);
  });
});

describe("findView", () => {
  it("searches until the normal matches arrive", () => {
    expect(view(run(), true)).toMatchObject({ status: "searching", ignored: null });
    expect(view(run(ignored("a", ["tmp/a"])), true)).toMatchObject({ status: "searching", rows: [] });
  });

  it("searches again while the next query is out over an empty list", () => {
    expect(view(run(answer("a"), ignored("a", [])), true)).toMatchObject({ status: "searching", ignored: null });
  });

  it("says nothing matches only once both searches have answered", () => {
    const waiting = run(answer("a"));
    expect(view(waiting)).toMatchObject({ status: null, ignored: { loading: true } });

    expect(view(findReducer(waiting, ignored("a", [])))).toMatchObject({ status: "empty", ignored: null });
  });

  it("counts a failed ignored search as answered", () => {
    expect(view(run(answer("a"), ignored("a", [], { failure: "unsupported" })))).toMatchObject({ status: "empty", ignored: null });
    expect(view(run(answer("a"), ignored("a", [], { failure: "error" })))).toMatchObject({ status: "empty", ignored: { failed: true } });
  });

  it("keeps the group of an empty answer whose listing was capped", () => {
    expect(view(run(answer("a", "one"), ignored("a", [], { capped: true }))).ignored).toMatchObject({ capped: true, matches: [] });
  });

  it("says when the ignored matches are only the best of them", () => {
    expect(view(run(answer("a"), ignored("a", ["tmp/a"], { truncated: true }))).ignored).toMatchObject({ truncated: true });
  });

  it("has no group when nothing ignored matches", () => {
    expect(view(run(answer("a", "one"), ignored("a", []))).ignored).toBeNull();
  });
});

describe("ignoredNote", () => {
  const group = { matches: [], loading: false, truncated: false, capped: false, failed: false };
  const cut = "First 50 matches";

  it("says what the group does not show", () => {
    expect(ignoredNote(group, cut)).toBeNull();
    expect(ignoredNote({ ...group, loading: true }, cut)).toBe("Searching…");
    expect(ignoredNote({ ...group, failed: true }, cut)).toBe("Couldn’t search ignored files");
    expect(ignoredNote({ ...group, capped: true, truncated: true }, cut)).toBe("Not all ignored files were searched");
    expect(ignoredNote({ ...group, truncated: true }, cut)).toBe(cut);
  });
});

describe("ignoredFailure", () => {
  it("takes a 404 for a server without the search, and anything else for a failure", () => {
    expect(ignoredFailure(new ApiError("Not Found", 404))).toBe("unsupported");
    expect(ignoredFailure(new ApiError("workspace unavailable", 503))).toBe("error");
    expect(ignoredFailure(new TypeError("Failed to fetch"))).toBe("error");
  });
});

describe("runFindAsks", () => {
  const asks = () => {
    const asked: string[] = [];
    let answer = () => {};
    const matches = () => {
      asked.push("matches");
      return new Promise<void>((resolve) => (answer = resolve));
    };
    return { asked, matches, ignored: () => asked.push("ignored"), answer: () => answer() };
  };

  it("runs both at once while the files are being listed", () => {
    const harness = asks();
    runFindAsks(harness.matches, harness.ignored, false);

    expect(harness.asked).toEqual(["matches", "ignored"]);
  });

  it("asks for ignored matches after the normal answer once they are listed", async () => {
    const harness = asks();
    runFindAsks(harness.matches, harness.ignored, true);
    expect(harness.asked).toEqual(["matches"]);

    harness.answer();
    await Promise.resolve();
    await Promise.resolve();
    expect(harness.asked).toEqual(["matches", "ignored"]);
  });
});

describe("trackOpenings", () => {
  it("counts each time the panel comes on screen", () => {
    const shown = { active: true, count: 0 };
    expect(trackOpenings(shown, true)).toBe(shown);

    const hidden = trackOpenings(shown, false);
    expect(hidden).toEqual({ active: false, count: 0 });
    expect(trackOpenings(hidden, true)).toEqual({ active: true, count: 1 });
  });
});

describe("fetchWorkspaceFindIgnored", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the listing and reads whether it was capped", async () => {
    const fetched = vi.fn(async () => new Response(JSON.stringify({ matches: [{ path: "tmp/a" }], truncated: true, capped: true })));
    vi.stubGlobal("fetch", fetched);

    const result = await fetchWorkspaceFindIgnored("http://host", "token", "s1", "a", "l1");

    expect(result).toEqual({ matches: [{ path: "tmp/a", kind: "file" }], truncated: true, capped: true });
    expect(fetched).toHaveBeenCalledWith("http://host/api/sessions/s1/workspace/find/ignored?q=a&listing=l1", expect.anything());
  });
});
