import { describe, expect, it } from "vitest";

import type { EventDiffPreview } from "../events";
import { diffStateFor } from "./useWorkspaceDiff";

const preview = { schemaVersion: 1, phase: "applied", files: [], totalAdditions: 0, totalDeletions: 0, truncated: false } as EventDiffPreview;

describe("diffStateFor", () => {
  it("shows nothing without a read to make", () => {
    expect(diffStateFor(null, { key: "a", data: preview, error: null })).toEqual({ data: null, loading: false, error: null });
  });

  it("shows loading until the read for this key has answered", () => {
    expect(diffStateFor("a", null)).toEqual({ data: null, loading: true, error: null });
  });

  it("never shows the answer to another key, such as another file's diff", () => {
    expect(diffStateFor("b", { key: "a", data: preview, error: null })).toEqual({ data: null, loading: true, error: null });
  });

  it("shows the answer or the failure of the read for this key", () => {
    expect(diffStateFor("a", { key: "a", data: preview, error: null })).toEqual({ data: preview, loading: false, error: null });
    expect(diffStateFor("a", { key: "a", data: null, error: "boom" })).toEqual({ data: null, loading: false, error: "boom" });
  });
});
