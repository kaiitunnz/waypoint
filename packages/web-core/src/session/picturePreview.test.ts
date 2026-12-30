import { describe, expect, it } from "vitest";

import { previewRound } from "./picturePreview";

describe("a preview's round of tries", () => {
  it("starts over once the socket has opened again after every source failed", () => {
    expect(previewRound({ since: 1, failed: 2 }, 2, 2)).toEqual({ since: 2, failed: 0 });
  });

  it("stands while the socket has not opened again", () => {
    const failed = { since: 1, failed: 2 };
    expect(previewRound(failed, 2, 1)).toBe(failed);
  });

  it("stands while a source is left to try", () => {
    for (const round of [{ since: 1, failed: 0 }, { since: 1, failed: 1 }]) expect(previewRound(round, 2, 5)).toBe(round);
  });
});
