import { describe, expect, it } from "vitest";

import type { WorkspaceFile } from "../api";
import { keepIfUnchanged } from "./useWorkspaceFile";

const file = (patch: Partial<WorkspaceFile> = {}): WorkspaceFile => ({ path: "a.py", size: 10, mtime: 5, truncated: false, binary: false, content: "x", ...patch });

describe("keepIfUnchanged", () => {
  it("keeps the file on screen when its time and size did not change", () => {
    const prev = file();
    expect(keepIfUnchanged(prev, file())).toBe(prev);
  });

  it("takes the new read when the time or the size changed", () => {
    const prev = file();
    const later = file({ mtime: 6 });
    const longer = file({ size: 11 });
    expect(keepIfUnchanged(prev, later)).toBe(later);
    expect(keepIfUnchanged(prev, longer)).toBe(longer);
  });

  it("takes the first read", () => {
    const first = file();
    expect(keepIfUnchanged(null, first)).toBe(first);
  });
});
