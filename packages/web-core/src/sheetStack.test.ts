import { describe, expect, it, vi } from "vitest";

import { createSheetStack } from "./sheetStack";

describe("createSheetStack", () => {
  it("makes the oldest sheet the host and the newest the top", () => {
    const stack = createSheetStack<string>();
    const first = stack.register(() => {});
    first.setSlot("slot-1");
    const second = stack.register(() => {});
    second.setSlot("slot-2");
    expect(stack.state()).toEqual({ host: first.id, top: second.id, slot: "slot-1" });
  });

  it("hands the host over when it closes first", () => {
    const stack = createSheetStack<string>();
    const first = stack.register(() => {});
    const second = stack.register(() => {});
    first.release();
    expect(stack.state()).toMatchObject({ host: second.id, top: second.id });
    second.release();
    expect(stack.state()).toMatchObject({ host: null, top: null });
  });

  it("closes the sheet in front", () => {
    const stack = createSheetStack();
    const under = vi.fn();
    const over = vi.fn();
    stack.register(under);
    stack.register(over);
    stack.closeTop();
    expect(over).toHaveBeenCalled();
    expect(under).not.toHaveBeenCalled();
  });

  it("keeps its state object while nothing changes", () => {
    const stack = createSheetStack();
    const handle = stack.register(() => {});
    const state = stack.state();
    const listener = vi.fn();
    stack.subscribe(listener);
    handle.setSlot(null);
    expect(stack.state()).toBe(state);
    expect(listener).not.toHaveBeenCalled();
  });
});
