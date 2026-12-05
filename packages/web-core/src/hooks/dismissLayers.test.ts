import { describe, expect, it } from "vitest";

import { dialogOpenAbove, nextLayer, openDialogLayer } from "./dismissLayers";

describe("dismiss layers", () => {
  it("sees a dialog opened after a layer until it is forgotten", () => {
    const before = nextLayer();
    const popover = nextLayer();
    expect(dialogOpenAbove(popover)).toBe(false);
    const forget = openDialogLayer();
    expect(dialogOpenAbove(popover)).toBe(true);
    expect(dialogOpenAbove(before)).toBe(true);
    forget();
    expect(dialogOpenAbove(popover)).toBe(false);
  });

  it("does not count a dialog the layer opened over", () => {
    const forget = openDialogLayer();
    const popover = nextLayer();
    expect(dialogOpenAbove(popover)).toBe(false);
    forget();
  });

  it("keeps a dialog until its own forget", () => {
    const layer = nextLayer();
    const first = openDialogLayer();
    const second = openDialogLayer();
    first();
    expect(dialogOpenAbove(layer)).toBe(true);
    second();
    expect(dialogOpenAbove(layer)).toBe(false);
  });
});
