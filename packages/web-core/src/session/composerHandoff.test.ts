import { describe, expect, it } from "vitest";

import { ComposerHandoff, HELD_MS } from "./composerHandoff";

const caret = { start: 2, end: 5 };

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

  it("focuses the end of the text after the person's own replacement with a pointer", () => {
    const handoff = new ComposerHandoff();
    handoff.expect("s1", true);
    // The box being replaced does not take it.
    expect(handoff.take("s1", 4)).toBeNull();
    expect(handoff.take("s2", 4)).toEqual({ start: 4, end: 4 });
    expect(handoff.take("s3", 4)).toBeNull();
  });

  it("raises no keyboard after the person's own replacement on touch", () => {
    const handoff = new ComposerHandoff();
    handoff.expect("s1", false);
    expect(handoff.take("s2", 4)).toBeNull();
  });

  it("keeps the caret on touch where the box had the focus", () => {
    const handoff = new ComposerHandoff();
    handoff.expect("s1", false);
    handoff.leave("s1", caret);
    expect(handoff.take("s2", 10)).toEqual(caret);
  });

  it("expects nothing after a failed replacement", () => {
    const handoff = new ComposerHandoff();
    handoff.expect("s1", true)();
    expect(handoff.take("s2", 4)).toBeNull();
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
    handoff.expect("s2", true);
    expect(handoff.wants("s3")).toBe(true);
  });

  it("keeps the first call's expectation when a second one fails", () => {
    const handoff = new ComposerHandoff();
    handoff.expect("s1", true);
    handoff.expect("s1", true)();
    expect(handoff.take("s2", 4)).toEqual({ start: 4, end: 4 });
  });
});
