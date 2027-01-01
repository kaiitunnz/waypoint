import { describe, expect, it } from "vitest";

import { arrivedUnder, FOLLOW_PX, FOLLOWING, moved, regained, REJOIN_PX, resized, revealed, scrolled, sent, settled, toggled, uncovered, type CoveredView, type Extent, type Follow } from "./follow";

const away: Follow = { following: false, hold: null };
// Toggled by a person who was at the end, or who was not.
const atEnd = toggled(FOLLOWING, 500);
const notAtEnd = toggled(away, 500);
// A view 400 px tall over 1000 px of content, so its end is at 600.
const at = (top: number, height = 1000, view = 400): Extent => ({ top, height, view });

describe("a toggled fold", () => {
  it("stops following at once, remembering that the person was at the end", () => {
    expect(toggled(FOLLOWING, 500)).toEqual({ following: false, hold: { scrollTop: 500 }, resumeOnSend: true });
    expect(toggled(away, 500).resumeOnSend).toBeUndefined();
    expect(toggled(toggled(FOLLOWING, 500), 500).resumeOnSend).toBe(true);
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
    expect(scrolled(held, at(500), at(480))).toBe(held);
  });

  it("gives way to a scroll of the person's own", () => {
    const held = settled(atEnd, false, 500, 400);
    expect(scrolled(held, at(580), at(500))).toEqual(FOLLOWING);
    expect(scrolled(held, at(100), at(500))).toEqual({ following: false, hold: null });
  });

  it("keeps holding through the transcript's own moves", () => {
    const held = moved(settled(atEnd, false, 500, 400), 640);
    expect(scrolled(held, at(640), at(600))).toBe(held);
    expect(sent(held)).toEqual(FOLLOWING);
    expect(moved(FOLLOWING, 640)).toBe(FOLLOWING);
  });

  it("brings a person who was at the end to what they send, and no one else", () => {
    expect(sent(settled(atEnd, false, 500, 400))).toEqual(FOLLOWING);
    expect(sent(settled(notAtEnd, false, 500, 400)).following).toBe(false);
    expect(sent(scrolled(settled(atEnd, false, 500, 400), at(100), at(500))).following).toBe(false);
    // Down as well as up, short of the end.
    expect(sent(scrolled(settled(atEnd, false, 100, 500), at(200), at(100))).following).toBe(false);
  });
});

describe("a move up off the end", () => {
  it("lets go of the end however short it is", () => {
    for (const lift of [1, 20, 60, 150, 400]) expect(scrolled(FOLLOWING, at(600 - lift), at(600))).toMatchObject({ following: false, hold: null });
  });

  it("is still the person's when content grew below at the same time", () => {
    expect(scrolled(FOLLOWING, at(580, 1040), at(600)).following).toBe(false);
  });

  it("is the layout's where content got shorter or the view changed height", () => {
    expect(scrolled(FOLLOWING, at(550, 960), at(600))).toBe(FOLLOWING);
    expect(scrolled(FOLLOWING, at(540, 1000, 460), at(600))).toBe(FOLLOWING);
    // The keyboard opens: the view shrinks and the browser leaves the offset short of the end.
    expect(scrolled(FOLLOWING, at(560, 1000, 300), at(600))).toBe(FOLLOWING);
  });

  it("is the bounce's where it starts past the end", () => {
    expect(scrolled(FOLLOWING, at(600), at(640))).toBe(FOLLOWING);
    expect(scrolled(FOLLOWING, at(590), at(640))).toBe(FOLLOWING);
  });

  it("is none that stops at the end", () => {
    expect(scrolled(FOLLOWING, at(599.5), at(600))).toBe(FOLLOWING);
  });
});

describe("a message sent from a view that let go", () => {
  const nudged = scrolled(FOLLOWING, at(580), at(600));

  it("takes a person who moved up a little to the end, however much has streamed in since", () => {
    expect(sent(nudged)).toEqual(FOLLOWING);
    expect(sent(scrolled(nudged, at(580, 2000), at(580, 2000)))).toEqual(FOLLOWING);
  });

  it("still takes them there after a fold is toggled or the view changes width", () => {
    expect(sent(settled(toggled(nudged, 580), false, 580, 20))).toEqual(FOLLOWING);
    expect(sent(resized(nudged, true, 560, 40))).toEqual(FOLLOWING);
  });

  it("leaves a person who went further up where they are", () => {
    for (const far of [scrolled(FOLLOWING, at(200), at(600)), scrolled(nudged, at(100), at(580))]) expect(sent(far)).toBe(far);
  });
});

describe("a view that follows", () => {
  it("stays so through every move that is not the person's up", () => {
    // Content grew under it, as when a picture lays out after a move to the end.
    expect(scrolled(FOLLOWING, at(600, 1330), at(600))).toBe(FOLLOWING);
    expect(scrolled(FOLLOWING, at(930, 1330), at(600, 1000))).toBe(FOLLOWING);
  });
});

describe("a view that let go", () => {
  const lifted = scrolled(FOLLOWING, at(580), at(600));

  it("follows again on a move back down to near the end", () => {
    expect(scrolled(away, at(600 - FOLLOW_PX + 1), at(600 - FOLLOW_PX - 20))).toEqual(FOLLOWING);
    // A move shorter than REJOIN_PX that reaches the end.
    expect(scrolled(lifted, at(600), at(597))).toEqual(FOLLOWING);
  });

  it("stays put further from the end than that", () => {
    expect(scrolled(away, at(600 - FOLLOW_PX - 1, 1000), at(100)).following).toBe(false);
  });

  it("ignores a tremor, and adds up a slow return", () => {
    let state: Follow = lifted;
    let top = 500;
    state = scrolled(state, at(top + 2), at(top));
    expect(state.following).toBe(false);
    for (top += 2; top < 500 + REJOIN_PX - 1; top += 1) state = scrolled(state, at(top + 1), at(top));
    expect(state.following).toBe(false);
    expect(scrolled(state, at(top + 1), at(top)).following).toBe(true);
  });

  it("starts the count again at each move up", () => {
    const down = scrolled(lifted, at(585), at(580));
    // Content shorter in the same move, so the move up is not read as leaving the end.
    const up = scrolled(down, at(570, 990), at(585));
    expect(up.down).toBeUndefined();
    expect(scrolled(up, at(575, 990), at(570, 990)).following).toBe(false);
  });

  it("reads content that landed above, or a view that changed height, as no move of the person's", () => {
    // Scroll anchoring moves the offset by what grew above it.
    expect(scrolled(lifted, at(880, 1300), at(580, 1000)).following).toBe(false);
    expect(scrolled(lifted, at(600, 1000, 380), at(560)).following).toBe(false);
  });

  it("does not follow again from a clamp to the end", () => {
    expect(scrolled(lifted, at(560, 960), at(580)).following).toBe(false);
  });
});

describe("a view moved to show something", () => {
  it("follows again where it lands at the end", () => {
    expect(revealed(0)).toEqual(FOLLOWING);
    expect(revealed(1)).toEqual(FOLLOWING);
  });

  it("stays where it is short of the end, however little", () => {
    expect(revealed(2)).toEqual(away);
    expect(revealed(FOLLOW_PX)).toEqual(away);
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
    expect(scrolled(held, at(640, 1199), at(640, 1199))).toBe(held);
    expect(scrolled(held, at(700, 1199), at(640, 1199)).following).toBe(true);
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
