import { describe, expect, it } from "vitest";

import { isServerName } from "./serverName";

describe("a server's name", () => {
  it.each(["studio-mac", "gpu_rig.2", "7", "a".repeat(32)])("takes %s", (name) => {
    expect(isServerName(name)).toBe(true);
  });

  it.each(["", "my server", "-flag", ".hidden", "a@b", "a".repeat(33), "café"])("refuses %s", (name) => {
    expect(isServerName(name)).toBe(false);
  });
});
