import { describe, expect, it } from "vitest";

import type { MeResponse } from "../types";
import { recalledMe, type MeMemo } from "./useLaunchContext";

const me = { default_cwd: "/home" } as MeResponse;

describe("recalledMe", () => {
  it("returns the last read for the same host and token", () => {
    expect(recalledMe({ current: { host: "h", token: "t", me } satisfies MeMemo }, "h", "t")).toBe(me);
  });

  it("never lends one backend's read, or one login's, to another", () => {
    const memo = { current: { host: "h", token: "t", me } };
    expect(recalledMe(memo, "other", "t")).toBeNull();
    expect(recalledMe(memo, "h", "other")).toBeNull();
  });

  it("has nothing before a first read or without a memo", () => {
    expect(recalledMe({ current: null }, "h", "t")).toBeNull();
    expect(recalledMe(undefined, "h", "t")).toBeNull();
  });
});
