import { describe, expect, it } from "vitest";

import { dialogOpenAbove, nextLayer, registerDialogLayer } from "./dismissLayers";

const panel = { current: null };

describe("dismiss layers", () => {
  it("sees a dialog opened after a layer, and none opened before it", () => {
    const before = nextLayer();
    const popover = nextLayer();
    expect(dialogOpenAbove(popover)).toBe(false);
    const forget = registerDialogLayer(nextLayer(), panel);
    expect(dialogOpenAbove(popover)).toBe(true);
    expect(dialogOpenAbove(before)).toBe(true);
    forget();
    expect(dialogOpenAbove(popover)).toBe(false);
  });

  it("does not count a dialog the layer opened over", () => {
    const dialog = nextLayer();
    const forget = registerDialogLayer(dialog, panel);
    const popover = nextLayer();
    expect(dialogOpenAbove(popover)).toBe(false);
    forget();
  });

  it("keeps a dialog until it is forgotten", () => {
    const layer = nextLayer();
    const first = registerDialogLayer(nextLayer(), panel);
    const second = registerDialogLayer(nextLayer(), panel);
    first();
    expect(dialogOpenAbove(layer)).toBe(true);
    second();
    expect(dialogOpenAbove(layer)).toBe(false);
  });
});
