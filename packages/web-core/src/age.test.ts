import { describe, expect, it } from "vitest";

import { ageOf } from "./age";

describe("ageOf", () => {
  it("is just now under 45 seconds", () => {
    expect(ageOf(0)).toEqual({ unit: "now" });
    expect(ageOf(44)).toEqual({ unit: "now" });
  });

  it("counts in the coarsest unit it rounds to", () => {
    expect(ageOf(45)).toEqual({ unit: "minute", count: 1 });
    expect(ageOf(59 * 60)).toEqual({ unit: "minute", count: 59 });
    expect(ageOf(60 * 60)).toEqual({ unit: "hour", count: 1 });
    expect(ageOf(23 * 3600)).toEqual({ unit: "hour", count: 23 });
    expect(ageOf(24 * 3600)).toEqual({ unit: "day", count: 1 });
    expect(ageOf(6 * 86400)).toEqual({ unit: "day", count: 6 });
    expect(ageOf(7 * 86400)).toEqual({ unit: "week", count: 1 });
    expect(ageOf(28 * 86400)).toEqual({ unit: "week", count: 4 });
  });

  it("gives up counting at five weeks", () => {
    expect(ageOf(35 * 86400)).toEqual({ unit: "date" });
  });
});
