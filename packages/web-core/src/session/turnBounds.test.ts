import { describe, expect, it } from "vitest";

import { eventWriter, turnEvents } from "../test-helpers";
import { startsTurn, turnStartIndex } from "./turnBounds";

describe("turnStartIndex", () => {
  it("starts just past the end of the turn before, or at the first event", () => {
    const make = eventWriter();
    const events = [...turnEvents(make, "one", 1), ...turnEvents(make, "two", 1)];
    expect(turnStartIndex(events, 3)).toBe(0);
    expect(turnStartIndex(events, events.length - 1)).toBe(5);
    expect([startsTurn(events, 0), startsTurn(events, 5), startsTurn(events, 6)]).toEqual([true, true, false]);
  });

  it("starts at the message that follows a turn cut short", () => {
    const make = eventWriter();
    const events = [...turnEvents(make, "one", 1, "interrupted"), make("tool_result", { item_id: "late" }), make("user_input")];
    expect(turnStartIndex(events, 6)).toBe(6);
    expect([startsTurn(events, 5), startsTurn(events, 6)]).toEqual([false, true]);
  });
});
