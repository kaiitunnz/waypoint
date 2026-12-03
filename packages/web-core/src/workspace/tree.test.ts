import { describe, expect, it } from "vitest";

import type { WorkspaceTreeEntry } from "../api";
import {
  ancestorDirs,
  initialTreeState,
  joinPath,
  mergePage,
  parentDir,
  refreshLimit,
  sortEntries,
  treeReducer,
  type TreeState,
} from "./tree";

const entry = (name: string, kind: WorkspaceTreeEntry["kind"] = "file"): WorkspaceTreeEntry => ({ name, kind, size: 1, mtime: 1 });
const names = (entries: WorkspaceTreeEntry[]) => entries.map((e) => e.name);

describe("sortEntries", () => {
  it("lists folders first, then names in locale order", () => {
    expect(names(sortEntries([entry("b.py"), entry("src", "dir"), entry("a.py"), entry("docs", "dir")]))).toEqual([
      "docs",
      "src",
      "a.py",
      "b.py",
    ]);
  });

  it("leaves its input alone", () => {
    const input = [entry("b"), entry("a")];
    sortEntries(input);
    expect(names(input)).toEqual(["b", "a"]);
  });
});

describe("mergePage", () => {
  it("appends a page, keeps a repeated name once and sorts the whole", () => {
    const merged = mergePage([entry("a"), entry("c")], [entry("c"), entry("b")]);
    expect(names(merged)).toEqual(["a", "b", "c"]);
  });
});

describe("refreshLimit", () => {
  it("asks the default page of a folder nothing was loaded of", () => {
    expect(refreshLimit(0)).toBeUndefined();
  });

  it("covers the pages loaded with Show more, within what the server allows", () => {
    expect(refreshLimit(120)).toBe(500);
    expect(refreshLimit(900)).toBe(900);
    expect(refreshLimit(5000)).toBe(2000);
  });
});

describe("paths", () => {
  it("joins and splits a folder path", () => {
    expect(joinPath("", "a")).toBe("a");
    expect(joinPath("a", "b")).toBe("a/b");
    expect(parentDir("a/b/c.py")).toBe("a/b");
    expect(parentDir("c.py")).toBe("");
  });

  it("lists the folders on the way to a path, itself last", () => {
    expect(ancestorDirs("a/b/c")).toEqual(["a", "a/b", "a/b/c"]);
    expect(ancestorDirs("")).toEqual([]);
    expect(ancestorDirs("/a//b/")).toEqual(["a", "a/b"]);
  });
});

describe("treeReducer", () => {
  const loaded = (state: TreeState, dir: string, ...list: WorkspaceTreeEntry[]) =>
    treeReducer(treeReducer(state, { type: "load-start", dir }), { type: "load-ok", dir, page: { entries: list, overflow: null } });

  it("starts with the root expanded and nothing loaded", () => {
    const state = initialTreeState();
    expect([...state.expanded]).toEqual([""]);
    expect(state.dirs.size).toBe(0);
  });

  it("keeps what a folder lists while it reloads", () => {
    const state = treeReducer(loaded(initialTreeState(), "", entry("a")), { type: "load-start", dir: "" });
    expect(state.dirs.get("")).toMatchObject({ loading: true, error: null });
    expect(names(state.dirs.get("")!.entries)).toEqual(["a"]);
  });

  it("sorts what a load returns and drops the loading flag", () => {
    const state = loaded(initialTreeState(), "", entry("b"), entry("src", "dir"));
    expect(names(state.dirs.get("")!.entries)).toEqual(["src", "b"]);
    expect(state.dirs.get("")!.loading).toBe(false);
  });

  it("empties a folder whose load failed and records why", () => {
    const state = treeReducer(loaded(initialTreeState(), "d", entry("a")), { type: "load-fail", dir: "d", error: "denied" });
    expect(state.dirs.get("d")).toEqual({ entries: [], overflow: null, loading: false, error: "denied" });
  });

  it("ignores a second request for the next page while one is out", () => {
    let state = loaded(initialTreeState(), "", entry("a"));
    state = treeReducer(state, { type: "more-start", dir: "" });
    const again = treeReducer(state, { type: "more-start", dir: "" });
    expect(again).toBe(state);
  });

  it("ignores a next-page request for a folder not loaded", () => {
    const state = initialTreeState();
    expect(treeReducer(state, { type: "more-start", dir: "x" })).toBe(state);
  });

  it("appends the next page without repeating a name and takes its overflow", () => {
    let state = treeReducer(loaded(initialTreeState(), "", entry("a"), entry("b")), { type: "more-start", dir: "" });
    state = treeReducer(state, { type: "more-ok", dir: "", page: { entries: [entry("b"), entry("c")], overflow: 4 } });
    expect(names(state.dirs.get("")!.entries)).toEqual(["a", "b", "c"]);
    expect(state.dirs.get("")).toMatchObject({ overflow: 4, loading: false });
  });

  it("keeps the loaded entries when the next page fails", () => {
    let state = treeReducer(loaded(initialTreeState(), "", entry("a")), { type: "more-start", dir: "" });
    state = treeReducer(state, { type: "more-fail", dir: "", error: "offline" });
    expect(names(state.dirs.get("")!.entries)).toEqual(["a"]);
    expect(state.dirs.get("")).toMatchObject({ loading: false, error: "offline" });
  });

  it("toggles a folder open and shut, and expands a chain", () => {
    let state = treeReducer(initialTreeState(), { type: "toggle", dir: "a" });
    expect(state.expanded.has("a")).toBe(true);
    state = treeReducer(state, { type: "toggle", dir: "a" });
    expect(state.expanded.has("a")).toBe(false);
    state = treeReducer(state, { type: "expand", dirs: ["x", "x/y"] });
    expect([...state.expanded].sort()).toEqual(["", "x", "x/y"]);
  });

  it("forgets everything on reset", () => {
    const state = treeReducer(treeReducer(loaded(initialTreeState(), "", entry("a")), { type: "toggle", dir: "a" }), { type: "reset" });
    expect(state.dirs.size).toBe(0);
    expect([...state.expanded]).toEqual([""]);
  });
});
