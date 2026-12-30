import { describe, expect, it } from "vitest";

import { inspectorActions, sessionEndAction, type InspectorActionOptions } from "./inspectorActions";

const options = (overrides: Partial<InspectorActionOptions> = {}): InspectorActionOptions => ({
  surface: "sheet",
  session: { status: "idle", pinned_at: null },
  hasPane: true,
  terminalOnly: false,
  view: "chat",
  dormant: false,
  hasFiles: true,
  canFork: false,
  ...overrides,
});

const exited = { status: "exited", pinned_at: null } as const;
const tiles = (overrides?: Partial<InspectorActionOptions>) => inspectorActions(options(overrides)).tiles;
const ids = (overrides?: Partial<InspectorActionOptions>) => tiles(overrides).map((action) => action.id);

describe("sessionEndAction", () => {
  it("terminates a live session and deletes a stopped one", () => {
    expect(sessionEndAction({ status: "running" })).toBe("terminate");
    expect(sessionEndAction({ status: "error" })).toBe("terminate");
    expect(sessionEndAction({ status: "exited" })).toBe("delete");
  });
});

describe("inspectorActions on the sheet", () => {
  it("lists every tile for a live chat session with a terminal pane", () => {
    expect(ids()).toEqual(["switch", "new", "terminal", "files", "workspace", "settings", "rename", "pin", "refresh", "terminate"]);
  });

  it("puts New session right after Switch, on every view and for an exited session too", () => {
    expect(tiles()[1]).toEqual({ id: "new", label: "New session" });
    expect(ids({ view: "terminal", hasPane: false, hasFiles: false })[1]).toBe("new");
    expect(ids({ session: exited, dormant: true })[1]).toBe("new");
  });

  it("offers Fork after New session where the session can fork", () => {
    expect(ids()).not.toContain("fork");
    expect(tiles({ canFork: true })[2]).toEqual({ id: "fork", label: "Fork" });
  });

  it("offers Chat in the terminal view and no switch for a terminal-only or pane-less transport", () => {
    expect(ids({ view: "terminal" })).toContain("chat");
    expect(ids({ view: "terminal" })).not.toContain("terminal");
    expect(ids({ terminalOnly: true })).not.toContain("terminal");
    expect(ids({ hasPane: false })).not.toContain("terminal");
  });

  it("turns Pin into Unpin for a pinned session", () => {
    expect(ids({ session: { status: "idle", pinned_at: "2026-11-28T00:00:00Z" } })).toContain("unpin");
    expect(ids({ session: { status: "idle", pinned_at: "2026-11-28T00:00:00Z" } })).not.toContain("pin");
  });

  it("offers files only where they exist, and the workspace apart from them", () => {
    expect(ids({ hasFiles: false })).not.toContain("files");
    expect(ids({ hasFiles: false })).toContain("workspace");
  });

  it("puts Reconnect before the end tile when the session is dormant", () => {
    expect(ids()).not.toContain("reconnect");
    expect(tiles({ session: exited, dormant: true }).slice(-2)).toEqual([
      { id: "reconnect", label: "Reconnect" },
      { id: "delete", label: "Delete", tone: "danger" },
    ]);
  });

  it("ends a live session by terminating it and an exited one by deleting it, as the last tile", () => {
    expect(tiles().at(-1)).toEqual({ id: "terminate", label: "Terminate", tone: "danger" });
    expect(tiles({ session: exited }).at(-1)).toEqual({ id: "delete", label: "Delete", tone: "danger" });
  });

  it("has no foot", () => {
    expect(inspectorActions(options()).foot).toBeNull();
  });
});

describe("inspectorActions in the side pane", () => {
  const pane = (overrides?: Partial<InspectorActionOptions>) => inspectorActions(options({ surface: "pane", ...overrides }));

  it("lists no tiles, since Settings is a tab and Schedule is the composer's", () => {
    expect(pane().tiles).toEqual([]);
  });

  it("keeps Reconnect and the end action at the foot", () => {
    expect(pane().foot).toEqual({ reconnect: null, end: { id: "terminate", label: "Terminate", tone: "danger" } });
    expect(pane({ dormant: true }).foot?.reconnect).toEqual({ id: "reconnect", label: "Reconnect" });
    expect(pane({ session: exited }).foot?.end).toEqual({ id: "delete", label: "Delete", tone: "danger" });
  });
});
