import { describe, expect, it } from "vitest";

import type { WorkspaceGitFileStatus } from "../api";
import { capChanges, changeFacts, changesStatus, CHANGES_STATUS_LABEL, dirtyDirs, gitBadge, indexByPath, isStaged, isUnstaged, listedChange, resolveChangeSelection, splitChanges, splitDir, renameTitle } from "./gitChanges";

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

describe("capChanges", () => {
  const paths = (files: WorkspaceGitFileStatus[]) => files.map((f) => f.path);
  // Eleven files, one of them (api.py) in both groups: twelve rows.
  const groups = splitChanges([
    file("api.py", "M", "M"),
    ...["b", "c", "d", "e"].map((name) => file(`${name}.py`, "M", " ")),
    ...["f", "g", "h", "i", "j", "k"].map((name) => file(`${name}.py`, " ", "M")),
  ]);

  it("counts what it hides in rows, so a file in both groups counts twice", () => {
    expect(groups.staged.length + groups.unstaged.length).toBe(12);
    const capped = capChanges(groups, 8, false);
    expect(capped.staged).toHaveLength(5);
    expect(paths(capped.unstaged)).toEqual(["api.py", "f.py", "g.py"]);
    expect(capped.hidden).toBe(4);
    expect(capped.overflows).toBe(true);
  });

  it("shows every row once expanded, still overflowing so it can be folded again", () => {
    const open = capChanges(groups, 8, true);
    expect(open.staged).toHaveLength(5);
    expect(open.unstaged).toHaveLength(7);
    expect(open.hidden).toBe(0);
    expect(open.overflows).toBe(true);
  });

  it("shows every row, with no way to fold, within the limit or with none", () => {
    for (const capped of [capChanges(groups, 12, false), capChanges(groups, undefined, false)]) {
      expect(capped.staged).toHaveLength(5);
      expect(capped.unstaged).toHaveLength(7);
      expect(capped.hidden).toBe(0);
      expect(capped.overflows).toBe(false);
    }
  });

  it("counts a hidden row of a file that is shown in the other group", () => {
    const capped = capChanges(groups, 5, false);
    expect(capped.staged).toHaveLength(5);
    expect(capped.unstaged).toEqual([]);
    // Seven rows are hidden, api.py's unstaged row among them, though only six files are not shown.
    expect(capped.hidden).toBe(7);
  });

  it("takes the whole limit from the staged group first, leaving none of the unstaged", () => {
    const capped = capChanges(groups, 3, false);
    expect(paths(capped.staged)).toEqual(["api.py", "b.py", "c.py"]);
    expect(capped.unstaged).toEqual([]);
    expect(capped.hidden).toBe(9);
  });
});

describe("changesStatus", () => {
  it("is loading until a read answers, then unreadable where none did", () => {
    expect(changesStatus(null, false)).toBe("loading");
    expect(changesStatus(null, true)).toBe("unreadable");
  });

  it("tells a repository without changes from a workspace without git", () => {
    expect(changesStatus({ enabled: true }, true)).toBe("clean");
    expect(changesStatus({ enabled: false }, true)).toBe("unavailable");
    expect(CHANGES_STATUS_LABEL.unavailable).toBe("Git status is not available here");
  });
});

describe("renameTitle and changeFacts", () => {
  it("titles a renamed file with where it came from, and no other", () => {
    expect(renameTitle({ path: "b.py", oldPath: "a.py" })).toBe("a.py → b.py");
    expect(renameTitle({ path: "b.py", oldPath: null })).toBeUndefined();
    expect(renameTitle({ path: "b.py", oldPath: "b.py" })).toBeUndefined();
  });

  it("names the kind of change and the group read", () => {
    expect(changeFacts(file("a.py", " ", "M"), false)).toBe("Modified · unstaged");
    expect(changeFacts(file("a.py", "A", " "), true)).toBe("Added · staged");
    expect(changeFacts({ ...file("src/b.py", "R", " "), oldPath: "lib/a.py" }, true)).toBe("Renamed from a.py · staged");
  });
});

describe("listedChange", () => {
  const listed = new Set(["src/gone.py", "README.md"]);

  it("finds a listed file by its absolute path or its path from the root", () => {
    expect(listedChange(listed, "/repo/src/gone.py", "/repo")).toBe("src/gone.py");
    expect(listedChange(listed, "src/gone.py", "/repo")).toBe("src/gone.py");
    expect(listedChange(listed, "./README.md", "/repo")).toBe("README.md");
  });

  it("finds nothing for a file git does not list, one outside the root or the root itself", () => {
    expect(listedChange(listed, "/repo/src/other.py", "/repo")).toBeNull();
    expect(listedChange(listed, "/elsewhere/src/gone.py", "/repo")).toBeNull();
    expect(listedChange(listed, "/repo", "/repo")).toBeNull();
  });
});
