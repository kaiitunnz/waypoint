import { describe, expect, it } from "vitest";

import { createDiffStatsLoader, diffStatKey, statusSignature, type DiffStat, type DiffStatRef } from "./diffStats";

const ref = (path: string, staged = false, signature = " M"): DiffStatRef => ({ path, staged, signature });

// A reader whose answers the test settles by hand.
function manualReader() {
  const pending: { ref: DiffStatRef; settle: (stat: DiffStat | null | Error) => void }[] = [];
  const read = (r: DiffStatRef) =>
    new Promise<DiffStat | null>((resolve, reject) => {
      pending.push({ ref: r, settle: (stat) => (stat instanceof Error ? reject(stat) : resolve(stat)) });
    });
  return { read, pending };
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("diffStatKey and statusSignature", () => {
  it("tells the staged and working-tree diffs of one file apart", () => {
    expect(diffStatKey(ref("a", true))).not.toBe(diffStatKey(ref("a", false)));
  });

  it("changes with the file's status", () => {
    const base = { indexStatus: " ", worktreeStatus: "M", untracked: false, oldPath: null };
    expect(statusSignature(base)).not.toBe(statusSignature({ ...base, indexStatus: "M" }));
    expect(statusSignature({ ...base, untracked: true })).not.toBe(statusSignature(base));
  });
});

describe("createDiffStatsLoader", () => {
  it("reads at most `concurrency` rows at a time, in the order asked", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read, 2);
    ["a", "b", "c", "d"].forEach((p) => loader.request(ref(p)));
    expect(pending.map((p) => p.ref.path)).toEqual(["a", "b"]);
    pending[0].settle({ additions: 1, deletions: 2 });
    await tick();
    expect(pending.map((p) => p.ref.path)).toEqual(["a", "b", "c"]);
    expect(loader.get(ref("a"))).toEqual({ additions: 1, deletions: 2 });
  });

  it("does not read a known or in-flight row twice", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    loader.request(ref("a"));
    loader.request(ref("a"));
    expect(pending).toHaveLength(1);
    pending[0].settle({ additions: 0, deletions: 0 });
    await tick();
    loader.request(ref("a"));
    expect(pending).toHaveLength(1);
  });

  it("drops a queued row that left the screen", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read, 1);
    loader.request(ref("a"));
    loader.request(ref("b"));
    loader.release(ref("b"));
    pending[0].settle({ additions: 1, deletions: 1 });
    await tick();
    expect(pending).toHaveLength(1);
    expect(loader.get(ref("b"))).toBeUndefined();
  });

  it("records a failed read as no counts and moves on", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read, 1);
    loader.request(ref("a"));
    loader.request(ref("b"));
    pending[0].settle(new Error("boom"));
    await tick();
    expect(loader.get(ref("a"))).toBeNull();
    expect(pending).toHaveLength(2);
  });

  it("keeps counts on screen after an invalidation and reads a row again when it is wanted", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    loader.request(ref("a"));
    pending[0].settle({ additions: 3, deletions: 0 });
    await tick();
    loader.invalidate();
    expect(loader.get(ref("a"))).toEqual({ additions: 3, deletions: 0 });
    loader.request(ref("a"));
    expect(pending).toHaveLength(2);
    pending[1].settle({ additions: 4, deletions: 0 });
    await tick();
    expect(loader.get(ref("a"))).toEqual({ additions: 4, deletions: 0 });
  });

  it("reads a wanted row again when an invalidation lands while it is being read", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    loader.request(ref("a"));
    loader.invalidate();
    pending[0].settle({ additions: 1, deletions: 0 });
    await tick();
    expect(pending).toHaveLength(2);
    pending[1].settle({ additions: 2, deletions: 0 });
    await tick();
    expect(loader.get(ref("a"))).toEqual({ additions: 2, deletions: 0 });
  });

  it("does not read a released row again after an invalidation in flight", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    loader.request(ref("a"));
    loader.invalidate();
    loader.release(ref("a"));
    pending[0].settle({ additions: 1, deletions: 0 });
    await tick();
    expect(pending).toHaveLength(1);
  });

  it("takes counts recorded elsewhere as read", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    loader.record(ref("a"), { additions: 2, deletions: 5 });
    loader.request(ref("a"));
    expect(pending).toHaveLength(0);
    expect(loader.get(ref("a"))).toEqual({ additions: 2, deletions: 5 });
  });

  it("reads the same file again when its status changes", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    loader.request(ref("a", false, " M"));
    loader.request(ref("a", false, "MM"));
    expect(pending).toHaveLength(2);
  });

  it("tells its subscribers whenever a count lands", async () => {
    const { read, pending } = manualReader();
    const loader = createDiffStatsLoader(read);
    let calls = 0;
    const stop = loader.subscribe(() => (calls += 1));
    loader.request(ref("a"));
    const before = loader.version();
    pending[0].settle({ additions: 1, deletions: 1 });
    await tick();
    expect(calls).toBe(1);
    expect(loader.version()).toBeGreaterThan(before);
    stop();
    loader.invalidate();
    expect(calls).toBe(1);
  });
});
