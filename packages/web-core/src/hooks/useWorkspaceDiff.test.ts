import { describe, expect, it } from "vitest";

import type { EventDiffPreview } from "../events";
import { diffStateFor, keepDiffIfUnchanged } from "./useWorkspaceDiff";

const preview = { schemaVersion: 1, phase: "applied", files: [], totalAdditions: 0, totalDeletions: 0, truncated: false } as EventDiffPreview;

const loadedFor = (identity: string, key: string, data: EventDiffPreview | null = preview, error: string | null = null) => ({ identity, key, data, error });

describe("diffStateFor", () => {
  it("shows nothing without a read to make", () => {
    expect(diffStateFor(null, null, loadedFor("f", "f|1"))).toEqual({ data: null, loading: false, error: null });
  });

  it("shows loading until the read for this key has answered", () => {
    expect(diffStateFor("f|1", "f", null)).toEqual({ data: null, loading: true, error: null });
  });

  it("never shows the answer to another file or slice, whatever the refresh", () => {
    expect(diffStateFor("g|1", "g", loadedFor("f", "f|1"))).toEqual({ data: null, loading: true, error: null });
    expect(diffStateFor("g|1", "g", loadedFor("f", "f|1"), true)).toEqual({ data: null, loading: true, error: null });
  });

  it("shows the answer or the failure of the read for this key", () => {
    expect(diffStateFor("f|1", "f", loadedFor("f", "f|1"))).toEqual({ data: preview, loading: false, error: null });
    expect(diffStateFor("f|1", "f", loadedFor("f", "f|1", null, "boom"))).toEqual({ data: null, loading: false, error: "boom" });
  });

  it("empties the diff at once for a new refresh unless asked to keep it", () => {
    expect(diffStateFor("f|2", "f", loadedFor("f", "f|1"))).toEqual({ data: null, loading: true, error: null });
  });

  it("keeps the file's last diff on screen, not loading, while a new refresh is read", () => {
    expect(diffStateFor("f|2", "f", loadedFor("f", "f|1"), true)).toEqual({ data: preview, loading: false, error: null });
  });

  it("shows the new answer once it lands", () => {
    const changed = { ...preview, totalAdditions: 3 } as EventDiffPreview;
    expect(diffStateFor("f|2", "f", loadedFor("f", "f|2", changed), true).data).toBe(changed);
  });
});

describe("keepDiffIfUnchanged", () => {
  it("hands back the previous diff itself when the new read is the same", () => {
    const same = JSON.parse(JSON.stringify(preview)) as EventDiffPreview;
    expect(keepDiffIfUnchanged(preview, same)).toBe(preview);
  });

  it("hands back the new diff when it differs, or when there was none", () => {
    const changed = { ...preview, totalAdditions: 3 } as EventDiffPreview;
    expect(keepDiffIfUnchanged(preview, changed)).toBe(changed);
    expect(keepDiffIfUnchanged(null, changed)).toBe(changed);
    expect(keepDiffIfUnchanged(preview, null)).toBeNull();
  });
});
