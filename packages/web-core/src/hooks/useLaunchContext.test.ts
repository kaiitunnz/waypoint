import { describe, expect, it } from "vitest";

import type { MeResponse } from "../types";
import { createMeMemo } from "./useLaunchContext";

const me = { default_cwd: "/home" } as MeResponse;

describe("createMeMemo", () => {
  it("recalls the last read for the same host and token", () => {
    const memo = createMeMemo();
    memo.keep("h", "t", me);
    expect(memo.recall("h", "t")).toBe(me);
  });

  it("never lends one backend's read, or one login's, to another", () => {
    const memo = createMeMemo();
    memo.keep("h", "t", me);
    expect(memo.recall("other", "t")).toBeNull();
    expect(memo.recall("h", "other")).toBeNull();
  });

  it("has nothing before a first read", () => {
    expect(createMeMemo().recall("h", "t")).toBeNull();
  });
});
