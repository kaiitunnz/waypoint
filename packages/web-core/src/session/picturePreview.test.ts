import { describe, expect, it } from "vitest";

import { ownSize, previewRound } from "./picturePreview";

describe("a preview's round of tries", () => {
  it("starts over once the socket has opened again after every source failed", () => {
    expect(previewRound({ since: 1, failed: 2 }, 2, 2)).toEqual({ since: 2, failed: 0 });
  });

  it("stands while the socket has not opened again", () => {
    const failed = { since: 1, failed: 2 };
    expect(previewRound(failed, 2, 1)).toBe(failed);
  });

  it("stands while a source is left to try or one has loaded", () => {
    for (const round of [{ since: 1, failed: 0 }, { since: 1, failed: 1 }]) expect(previewRound(round, 2, 5)).toBe(round);
  });
});

describe("the size a loaded preview shows", () => {
  it("is the original's", () => {
    expect(ownSize({ width: 3000, height: 2000 }, null)).toEqual({ width: 3000, height: 2000 });
  });

  it("is a thumbnail's under the size asked for", () => {
    expect(ownSize({ width: 100, height: 60 }, 256)).toEqual({ width: 100, height: 60 });
  });

  it("is unknown from a thumbnail at the size asked for, which may be of a larger picture", () => {
    expect(ownSize({ width: 256, height: 60 }, 256)).toBeNull();
    expect(ownSize({ width: 60, height: 640 }, 640)).toBeNull();
  });
});
