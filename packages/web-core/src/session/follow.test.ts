import { describe, expect, it } from "vitest";

import { arrivedUnder, FOLLOW_PX, FOLLOWING, moved, outgrown, regained, resized, scrolled, sent, settled, toggled, uncovered, type CoveredView, type Follow } from "./follow";

const away: Follow = { following: false, hold: null };
// Toggled by a person who was at the end, or who was not.
const atEnd = toggled(FOLLOWING, 500);
const notAtEnd = toggled(away, 500);

describe("a toggled fold", () => {
  it("stops following at once, remembering that the person was at the end", () => {
    expect(toggled(FOLLOWING, 500)).toEqual({ following: false, hold: { scrollTop: 500, resumeOnSend: true } });
    expect(toggled(away, 500).hold?.resumeOnSend).toBe(false);
    expect(toggled(toggled(FOLLOWING, 500), 500).hold?.resumeOnSend).toBe(true);
  });

  it("stays held once opened, even when nothing is below", () => {
    expect(settled(atEnd, false, 500, 0).following).toBe(false);
  });

  it("follows again when closing leaves the view at the end, and not otherwise", () => {
    expect(settled(atEnd, true, 500, 0)).toEqual(FOLLOWING);
    expect(settled(atEnd, true, 500, 40).following).toBe(false);
  });

  it("ignores a scroll that leaves the view where it was held", () => {
    const held = settled(atEnd, false, 500, 40);
    expect(scrolled(held, 500, 40)).toBe(held);
  });

  it("gives way to a scroll of the person's own", () => {
    const held = settled(atEnd, false, 500, 400);
    expect(scrolled(held, 880, 20)).toEqual({ following: true, hold: null });
    expect(scrolled(held, 100, 800)).toEqual({ following: false, hold: null });
  });

  it("keeps holding through the transcript's own moves", () => {
    const held = moved(settled(atEnd, false, 500, 400), 640);
    expect(scrolled(held, 640, 100)).toBe(held);
    expect(moved(FOLLOWING, 640)).toBe(FOLLOWING);
  });

  it("brings a person who was at the end to what they send, and no one else", () => {
    expect(sent(settled(atEnd, false, 500, 400))).toEqual(FOLLOWING);
    expect(sent(settled(notAtEnd, false, 500, 400)).following).toBe(false);
    expect(sent(scrolled(settled(atEnd, false, 500, 400), 100, 800)).following).toBe(false);
  });
});

describe("scrolled", () => {
  it("follows near the end", () => {
    expect(scrolled(away, 900, FOLLOW_PX - 1).following).toBe(true);
    expect(scrolled(FOLLOWING, 600, FOLLOW_PX).following).toBe(false);
  });
});

describe("outgrown", () => {
  const placed = { top: 271, height: 1029 };

  it("sees content that grew under a followed view", () => {
    expect(outgrown(FOLLOWING, { top: 271, height: 1359 }, placed)).toBe(true);
    expect(outgrown(FOLLOWING, { top: 300, height: 1359 }, placed)).toBe(true);
  });

  it("leaves a move back up to the person, however the content grew", () => {
    expect(outgrown(FOLLOWING, { top: 270, height: 1359 }, placed)).toBe(false);
  });

  it("says nothing where the content did not grow", () => {
    expect(outgrown(FOLLOWING, { top: 271, height: 1029 }, placed)).toBe(false);
    expect(outgrown(FOLLOWING, { top: 271, height: 900 }, placed)).toBe(false);
  });

  it("leaves a view that does not follow to the scroll rule", () => {
    expect(outgrown(away, { top: 271, height: 1359 }, placed)).toBe(false);
  });
});

describe("a resized view", () => {
  it("follows again where the resize moved it to the end", () => {
    expect(resized(away, true, 500, 0)).toEqual(FOLLOWING);
    expect(resized(away, true, 500, 1)).toEqual(FOLLOWING);
  });

  it("follows again where the whole transcript now fits, with nothing to jump to", () => {
    expect(resized(away, false, 0, 0)).toEqual(FOLLOWING);
  });

  it("does not resume following by being put back near the end", () => {
    const held = resized(away, true, 640, FOLLOW_PX - 1);
    expect(held.following).toBe(false);
    expect(scrolled(held, 640, FOLLOW_PX - 1)).toBe(held);
    expect(scrolled(held, 700, FOLLOW_PX - 61).following).toBe(true);
  });

  it("keeps an opened fold held in a transcript that fits, which a resize does not move", () => {
    const held = settled(atEnd, false, 0, 0);
    expect(resized(held, false, 0, 0)).toEqual(held);
    expect(resized(held, true, 0, 0)).toEqual(FOLLOWING);
  });

  it("still brings a person who was at the end to what they send", () => {
    expect(sent(resized(settled(atEnd, false, 500, 400), true, 700, 300))).toEqual(FOLLOWING);
    expect(sent(resized(away, true, 700, 300)).following).toBe(false);
  });
});

describe("a covered view", () => {
  // 140px above the end of 2000px of messages, 600px tall with the keyboard up.
  const followed: CoveredView = { follow: FOLLOWING, gap: 140, height: 600, messages: 2000 };
  const held: CoveredView = { ...followed, follow: away };

  it("goes to the end when messages arrived and it follows them", () => {
    expect(uncovered(followed, 600, 2100)).toBe("end");
    expect(uncovered(followed, 900, 2100)).toBe("end");
    expect(arrivedUnder(followed, 2100)).toBe(true);
    expect(arrivedUnder(held, 2100)).toBe(false);
  });

  it("is put back when nothing arrived, and held there until it has its height again", () => {
    expect(uncovered(followed, 600, 2000)).toBe("back");
    expect(uncovered(followed, 400, 2000)).toBe("back");
    expect(uncovered(followed, 900, 2000)).toBe("hold");
    expect(uncovered(held, 900, 2100)).toBe("hold");
    expect(regained(followed, 601)).toBe(true);
    expect(regained(followed, 602)).toBe(false);
  });

  it("is left where its turns keep it when held and messages changed", () => {
    expect(uncovered(held, 600, 2100)).toBe("leave");
  });
});
