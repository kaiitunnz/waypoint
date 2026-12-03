import { describe, expect, it } from "vitest";

import {
  isPhoneLayout,
  MULTI_COLUMN_QUERY,
  PANE_AUTO_QUERY,
  RAIL_AUTO_QUERY,
  railFolds,
  sidePanelMode,
} from "./layoutRules";

const minWidth = (query: string) => Number(/min-width: (\d+)px/.exec(query)?.[1]);

describe("sidePanelMode", () => {
  it("puts the panels beside the conversation wherever there is room, for either input", () => {
    expect(sidePanelMode(true, true)).toBe("columns");
    expect(sidePanelMode(false, true)).toBe("columns");
  });

  it("draws them over a narrow pointer window", () => {
    expect(sidePanelMode(true, false)).toBe("drawers");
  });

  it("leaves them out of a narrow touch screen", () => {
    expect(sidePanelMode(false, false)).toBe("none");
  });
});

describe("isPhoneLayout", () => {
  it("is only a touch screen with room for one column", () => {
    expect(isPhoneLayout(false, false)).toBe(true);
    expect(isPhoneLayout(true, false)).toBe(false);
    expect(isPhoneLayout(false, true)).toBe(false);
    expect(isPhoneLayout(true, true)).toBe(false);
  });
});

describe("breakpoints", () => {
  it("opens the rail before the side pane, both above the one-column width", () => {
    expect(minWidth(MULTI_COLUMN_QUERY)).toBeLessThan(minWidth(RAIL_AUTO_QUERY));
    expect(minWidth(RAIL_AUTO_QUERY)).toBeLessThan(minWidth(PANE_AUTO_QUERY));
  });
});

describe("railFolds", () => {
  const wide = { railOpen: true, paneOpen: true, paneWide: true };

  it("folds the rail for a wide pane that would leave the conversation too little", () => {
    // 1376 wide screen (a 1440 window less the nav): 1376 - 272 - 880 = 224 < 496
    expect(railFolds({ ...wide, screenWidth: 1376, paneWidth: 880 })).toBe(true);
    expect(railFolds({ ...wide, screenWidth: 886, paneWidth: 556 })).toBe(true);
  });

  it("keeps the rail where the conversation still has room beside it", () => {
    expect(railFolds({ ...wide, screenWidth: 1856, paneWidth: 880 })).toBe(false);
    expect(railFolds({ ...wide, screenWidth: 1376, paneWidth: 560 })).toBe(false);
  });

  it("folds only below the width the conversation keeps", () => {
    // 1376 - 272 - 608 = 496 stays; one pixel more of pane leaves 495.
    expect(railFolds({ ...wide, screenWidth: 1376, paneWidth: 608 })).toBe(false);
    expect(railFolds({ ...wide, screenWidth: 1376, paneWidth: 609 })).toBe(true);
  });

  it("never folds for the narrow Overview and Settings pane, however tight the window", () => {
    expect(railFolds({ ...wide, paneWide: false, screenWidth: 900, paneWidth: 340 })).toBe(false);
  });

  it("has nothing to fold unless the rail and the pane are both open", () => {
    expect(railFolds({ ...wide, railOpen: false, screenWidth: 900, paneWidth: 880 })).toBe(false);
    expect(railFolds({ ...wide, paneOpen: false, screenWidth: 900, paneWidth: 880 })).toBe(false);
  });
});
