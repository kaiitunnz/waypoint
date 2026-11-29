import { describe, expect, it } from "vitest";

import type { WorkspaceGitFileStatus, WorkspaceGitStatus } from "../api";
import { changeLetter, changesCountText, summarizeChanges } from "./changesSummary";

const file = (path: string, indexStatus = " ", worktreeStatus = " ", untracked = false): WorkspaceGitFileStatus => ({
  path,
  oldPath: null,
  indexStatus,
  worktreeStatus,
  untracked,
});

const status = (files: WorkspaceGitFileStatus[], patch: Partial<WorkspaceGitStatus> = {}): WorkspaceGitStatus => ({
  enabled: true,
  branch: "fix/retry-loop",
  detached: false,
  files,
  ...patch,
});

const letters = (...files: WorkspaceGitFileStatus[]) => summarizeChanges(status(files))?.files.map((changed) => changed.letter);

describe("summarizeChanges", () => {
  it("is nothing where git is off or the status could not be read", () => {
    expect(summarizeChanges(null)).toBeNull();
    expect(summarizeChanges(status([], { enabled: false }))).toBeNull();
  });

  it("reads a file's letter from untracked first, then the staged column, then the working tree", () => {
    expect(letters(file("a", "?", "?", true))).toEqual(["U"]);
    expect(letters(file("a", "A", "M"))).toEqual(["A"]);
    expect(letters(file("a", " ", "D"))).toEqual(["D"]);
    expect(letters(file("a", "R", " "))).toEqual(["R"]);
    expect(letters(file("a", "C", " "))).toEqual(["C"]);
    expect(letters(file("a", " ", "M"))).toEqual(["M"]);
    expect(letters(file("a", "T", " "))).toEqual(["M"]);
  });

  it("reads a copy as its own letter, so v1's explorer and the inspector agree", () => {
    expect(changeLetter(file("a", "C", " "))).toBe("C");
    expect(changeLetter(file("a", " ", "C"))).toBe("C");
  });

  it("counts a file once however many columns it changed in", () => {
    const summary = summarizeChanges(status([file("a.py", "M", "M"), file("a.py", " ", "M"), file("b.py", " ", " ", true)]));
    expect(summary?.count).toBe(2);
    expect(summary?.files).toEqual([
      { path: "a.py", letter: "M" },
      { path: "b.py", letter: "U" },
    ]);
  });

  it("carries the branch", () => {
    expect(summarizeChanges(status([]))).toMatchObject({ count: 0, branch: "fix/retry-loop" });
    expect(summarizeChanges(status([], { branch: null, detached: true }))).toMatchObject({ branch: null });
  });
});

describe("changesCountText", () => {
  it("says none, one file, or how many", () => {
    expect([0, 1, 3].map(changesCountText)).toEqual(["None", "1 file", "3 files"]);
  });
});
