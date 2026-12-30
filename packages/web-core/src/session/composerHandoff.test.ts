import { describe, expect, it } from "vitest";

import { ComposerHandoff, HELD_MS } from "./composerHandoff";

const caret = { start: 2, end: 5 };

const replaced = (handoff: ComposerHandoff, sessionId: string, pointer: boolean) => handoff.duringReplacement(sessionId, pointer, () => Promise.resolve());
const failed = () => Promise.reject(new Error("refused"));

describe("ComposerHandoff", () => {
  it("leaves the focus alone where nothing was handed over", () => {
    expect(new ComposerHandoff().take("s2", 10)).toBeNull();
  });

  it("gives the replacing box the caret of the one that had the focus, once", () => {
    const handoff = new ComposerHandoff();
    handoff.leave("s1", caret);
    expect(handoff.take("s2", 10)).toEqual(caret);
    expect(handoff.take("s2", 10)).toBeNull();
  });

  it("forgets a caret left for a box of the same session", () => {
    const handoff = new ComposerHandoff();
    handoff.leave("s1", caret);
    expect(handoff.take("s1", 10)).toBeNull();
    expect(handoff.take("s2", 10)).toBeNull();
  });

  it("focuses the end of the text after the person's own replacement with a pointer", async () => {
    const handoff = new ComposerHandoff();
    await replaced(handoff, "s1", true);
    // The box being replaced does not take it.
    expect(handoff.take("s1", 4)).toBeNull();
    expect(handoff.take("s2", 4)).toEqual({ start: 4, end: 4 });
    expect(handoff.take("s3", 4)).toBeNull();
  });

  it("raises no keyboard after the person's own replacement on touch", async () => {
    const handoff = new ComposerHandoff();
    await replaced(handoff, "s1", false);
    expect(handoff.take("s2", 4)).toBeNull();
  });

  it("keeps the caret on touch where the box had the focus", async () => {
    const handoff = new ComposerHandoff();
    await replaced(handoff, "s1", false);
    handoff.leave("s1", caret);
    expect(handoff.take("s2", 10)).toEqual(caret);
  });

  it("answers as the call does, and expects nothing after a failed one", async () => {
    const handoff = new ComposerHandoff();
    await expect(handoff.duringReplacement("s1", true, () => Promise.resolve("done"))).resolves.toBe("done");
    expect(handoff.take("s2", 4)).not.toBeNull();
    await expect(handoff.duringReplacement("s2", true, failed)).rejects.toThrow("refused");
    expect(handoff.take("s3", 4)).toBeNull();
  });

  it("forgets a caret once the person moves on, or once it is old", () => {
    let now = 0;
    const handoff = new ComposerHandoff(() => now);
    handoff.leave("s1", caret);
    handoff.forget();
    expect(handoff.take("s2", 10)).toBeNull();
    handoff.leave("s1", caret);
    now = HELD_MS;
    expect(handoff.wants("s2")).toBe(true);
    now = HELD_MS + 1;
    expect(handoff.wants("s2")).toBe(false);
    expect(handoff.take("s2", 10)).toBeNull();
  });

  it("says whether a box is about to take the focus, without taking it", () => {
    const handoff = new ComposerHandoff();
    expect(handoff.wants("s2")).toBe(false);
    handoff.leave("s1", caret);
    expect(handoff.wants("s1")).toBe(false);
    expect(handoff.wants("s2")).toBe(true);
    expect(handoff.take("s2", 10)).toEqual(caret);
    void handoff.duringReplacement("s2", true, () => new Promise(() => undefined));
    expect(handoff.wants("s3")).toBe(true);
  });

  it("keeps a later replacement's expectation when an earlier one fails late", async () => {
    const handoff = new ComposerHandoff();
    let fail: (error: Error) => void = () => undefined;
    const lost = handoff.duringReplacement("s1", true, () => new Promise((_, reject) => (fail = reject)));
    expect(handoff.take("s2", 4)).not.toBeNull();
    await replaced(handoff, "s2", true);
    fail(new Error("dropped"));
    await expect(lost).rejects.toThrow("dropped");
    expect(handoff.take("s3", 4)).toEqual({ start: 4, end: 4 });
  });

  it("keeps the first call's expectation when a second one fails", async () => {
    const handoff = new ComposerHandoff();
    void handoff.duringReplacement("s1", true, () => new Promise(() => undefined));
    await expect(handoff.duringReplacement("s1", true, failed)).rejects.toThrow("refused");
    expect(handoff.take("s2", 4)).toEqual({ start: 4, end: 4 });
  });
});
