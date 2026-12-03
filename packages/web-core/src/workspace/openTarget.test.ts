import { describe, expect, it } from "vitest";

import { diffFallsBack, planOpen } from "./openTarget";

describe("planOpen", () => {
  it("reveals a folder in the tree and opens nothing", () => {
    expect(planOpen({ kind: "dir", path: "backend/tests" })).toEqual({
      kind: "dir",
      revealDir: "backend/tests",
      pane: "tree",
      previewMode: "content",
      diffStaged: undefined,
      diffCheck: null,
    });
  });

  it("opens a file as its Content and reveals its folder", () => {
    expect(planOpen({ kind: "file", path: "docs/README.md" })).toEqual({
      kind: "file",
      revealDir: "docs",
      pane: "preview",
      previewMode: "content",
      diffStaged: undefined,
      diffCheck: null,
    });
    expect(planOpen({ kind: "file", path: "top.md" }).revealDir).toBe("");
  });

  it("reveals nothing where the request says not to", () => {
    expect(planOpen({ kind: "file", path: "docs/README.md", reveal: false }).revealDir).toBeNull();
  });

  it("opens a Diff on the working tree unless a slice is named, and has git check it", () => {
    const plan = planOpen({ kind: "file", path: "a/b.py", mode: "diff" });
    expect(plan).toMatchObject({ previewMode: "diff", diffStaged: false, diffCheck: "a/b.py" });
    expect(planOpen({ kind: "file", path: "a/b.py", mode: "diff", staged: true }).diffStaged).toBe(true);
  });

  it("leaves the slice alone for a Content request", () => {
    expect(planOpen({ kind: "file", path: "a/b.py" }).diffStaged).toBeUndefined();
  });
});

describe("diffFallsBack", () => {
  it("falls back for the requested file that git does not list", () => {
    expect(diffFallsBack("a.py", "a.py", false)).toBe(true);
  });

  it("keeps the Diff of a listed file, of another file, and where nothing was requested", () => {
    expect(diffFallsBack("a.py", "a.py", true)).toBe(false);
    expect(diffFallsBack("a.py", "b.py", false)).toBe(false);
    expect(diffFallsBack(null, "a.py", false)).toBe(false);
  });
});
