import { describe, expect, it } from "vitest";

import type { WorkspaceGitFileStatus } from "../api";
import { dirtyDirs, gitBadge, indexByPath, isStaged, isUnstaged, resolveChangeSelection, sharedNames, splitChanges, splitDir } from "./gitChanges";

const file = (path: string, indexStatus = " ", worktreeStatus = " ", untracked = false): WorkspaceGitFileStatus => ({
  path,
  oldPath: null,
  indexStatus,
  worktreeStatus,
  untracked,
});

describe("gitBadge", () => {
  it("reads untracked first, then the staged column, then the working tree", () => {
    expect(gitBadge(file("a", "?", "?", true))).toEqual({ letter: "U", kind: "untracked" });
    expect(gitBadge(file("a", "A", "M"))).toEqual({ letter: "A", kind: "added" });
    expect(gitBadge(file("a", " ", "D"))).toEqual({ letter: "D", kind: "deleted" });
    expect(gitBadge(file("a", "R", " "))).toEqual({ letter: "R", kind: "renamed" });
    expect(gitBadge(file("a", " ", "M"))).toEqual({ letter: "M", kind: "modified" });
    expect(gitBadge(file("a", "T", " "))).toEqual({ letter: "M", kind: "modified" });
  });

  it("colours a copy as added, keeping its own letter", () => {
    expect(gitBadge(file("a", "C", " "))).toEqual({ letter: "C", kind: "added" });
  });
});

describe("splitChanges", () => {
  it("puts a file staged and edited since in both groups", () => {
    const groups = splitChanges([file("a", "M", "M"), file("b", " ", "M"), file("c", "A", " "), file("d", "?", "?", true)]);
    expect(groups.staged.map((f) => f.path)).toEqual(["a", "c"]);
    expect(groups.unstaged.map((f) => f.path)).toEqual(["a", "b", "d"]);
    expect(groups.showLabels).toBe(true);
  });

  it("shows no group labels while only one group has files", () => {
    expect(splitChanges([file("a", "M", " ")]).showLabels).toBe(false);
    expect(splitChanges([file("a", " ", "M")]).showLabels).toBe(false);
    expect(splitChanges([]).showLabels).toBe(false);
  });

  it("never counts an untracked file as staged", () => {
    expect(isStaged(file("a", "?", "?", true))).toBe(false);
    expect(isUnstaged(file("a", "?", "?", true))).toBe(true);
  });
});

describe("dirtyDirs", () => {
  it("lists every ancestor folder of a changed file", () => {
    expect([...dirtyDirs([file("backend/src/waypoint/runtime.py"), file("README.md"), file("backend/tests/t.py")])].sort()).toEqual([
      "backend",
      "backend/src",
      "backend/src/waypoint",
      "backend/tests",
    ]);
  });

  it("has none for files at the root", () => {
    expect(dirtyDirs([file("README.md")]).size).toBe(0);
  });
});

describe("indexByPath and splitDir", () => {
  it("indexes by path", () => {
    expect(indexByPath([file("a"), file("b")]).get("b")?.path).toBe("b");
  });

  it("splits a path without a trailing slash on the folder", () => {
    expect(splitDir("a/b/c.py")).toEqual({ name: "c.py", dir: "a/b" });
    expect(splitDir("c.py")).toEqual({ name: "c.py", dir: "" });
  });
});

describe("sharedNames", () => {
  it("finds the names that more than one path shares", () => {
    expect([...sharedNames(["a/x.py", "b/x.py", "c/y.py"])]).toEqual(["x.py"]);
    expect(sharedNames(["a/x.py", "b/y.py"]).size).toBe(0);
  });
});

describe("resolveChangeSelection", () => {
  const groups = splitChanges([file("a", "M", "M"), file("b", " ", "M"), file("c", "A", " ")]);

  it("keeps a selection whose row is still listed", () => {
    expect(resolveChangeSelection({ path: "a", staged: false }, groups)).toEqual({ path: "a", staged: false });
    expect(resolveChangeSelection({ path: "c", staged: true }, groups)).toEqual({ path: "c", staged: true });
  });

  it("moves to the same file in the other group when its row left this one", () => {
    expect(resolveChangeSelection({ path: "b", staged: true }, groups)).toEqual({ path: "b", staged: false });
    expect(resolveChangeSelection({ path: "c", staged: false }, groups)).toEqual({ path: "c", staged: true });
  });

  it("opens the first row, staged first, where there is no selection or its file is gone", () => {
    expect(resolveChangeSelection(null, groups)).toEqual({ path: "a", staged: true });
    expect(resolveChangeSelection({ path: "gone", staged: false }, groups)).toEqual({ path: "a", staged: true });
    expect(resolveChangeSelection(null, splitChanges([file("b", " ", "M")]))).toEqual({ path: "b", staged: false });
  });

  it("selects nothing over no changes", () => {
    expect(resolveChangeSelection({ path: "a", staged: true }, splitChanges([]))).toBeNull();
  });
});
