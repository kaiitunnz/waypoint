import { describe, expect, it } from "vitest";

import { isSessionTarget, markTargetConnected, resolveActiveTargetId, resolveSessionTarget } from "./launchTargets";
import type { LaunchTargetSummary } from "./types";

const target = (id: string, connected?: boolean): LaunchTargetSummary => ({
  id,
  name: id,
  kind: "ssh",
  supported_backends: ["claude_code"],
  default_backend: "claude_code",
  auth: "password",
  connected,
});

describe("markTargetConnected", () => {
  it("returns the same array when nothing changes", () => {
    const targets = [target("a", true)];
    expect(markTargetConnected(targets, "a", true)).toBe(targets);
    expect(markTargetConnected(targets, "missing", false)).toBe(targets);
  });

  it("updates only the named target", () => {
    const targets = [target("a", false), target("b", false)];
    const next = markTargetConnected(targets, "b", true);
    expect(next).not.toBe(targets);
    expect(next.map((t) => t.connected)).toEqual([false, true]);
    expect(targets[1].connected).toBe(false);
  });
});

describe("resolveActiveTargetId", () => {
  it("keeps a stored id the backend still lists", () => {
    expect(resolveActiveTargetId([target("a")], "a")).toBe("a");
  });

  it("falls back to the host itself", () => {
    expect(resolveActiveTargetId([target("a")], "gone")).toBe("");
    expect(resolveActiveTargetId([], "a")).toBe("");
  });
});

describe("resolveSessionTarget", () => {
  const targets = [target("a"), target("b")];

  it("keeps a session on this host on this host, whatever the home has chosen", () => {
    expect(resolveSessionTarget(targets, null, "b")).toBe("");
    expect(resolveSessionTarget(targets, undefined, "b")).toBe("");
  });

  it("keeps a session on a target the backend still lists, apart from the home's choice", () => {
    expect(resolveSessionTarget(targets, "a", "b")).toBe("a");
  });

  it("starts where the home does when the target is gone", () => {
    expect(resolveSessionTarget(targets, "gone", "b")).toBe("b");
    expect(resolveSessionTarget([], "a", "")).toBe("");
  });
});

describe("isSessionTarget", () => {
  it("is true only for the target the session runs on", () => {
    expect(isSessionTarget({ launch_target_id: "a" }, "a")).toBe(true);
    expect(isSessionTarget({ launch_target_id: "a" }, "b")).toBe(false);
    expect(isSessionTarget({ launch_target_id: "a" }, "")).toBe(false);
  });

  it("reads a session on this host as the empty target", () => {
    expect(isSessionTarget({ launch_target_id: null }, "")).toBe(true);
    expect(isSessionTarget({}, "")).toBe(true);
    expect(isSessionTarget({ launch_target_id: null }, "a")).toBe(false);
  });
});
