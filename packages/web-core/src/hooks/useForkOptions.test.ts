import { describe, expect, it } from "vitest";

import { countTurnEnds, type TurnEnds } from "./useForkOptions";

describe("countTurnEnds", () => {
  it("counts a turn when it ends, not when it starts", () => {
    const idle: TurnEnds = { working: false, ended: 0 };
    const running = countTurnEnds(idle, true);

    expect(running).toEqual({ working: true, ended: 0 });
    expect(countTurnEnds(running, false)).toEqual({ working: false, ended: 1 });
    // Unchanged, it is the same object, so that nothing renders again.
    expect(countTurnEnds(running, true)).toBe(running);
  });
});
