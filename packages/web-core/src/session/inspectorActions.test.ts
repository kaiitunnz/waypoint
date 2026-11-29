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
  ...overrides,
});

const ids = (overrides?: Partial<InspectorActionOptions>) => inspectorActions(options(overrides)).main.map((action) => action.id);

describe("sessionEndAction", () => {
  it("terminates a live session and deletes a stopped one", () => {
    expect(sessionEndAction({ status: "running" })).toBe("terminate");
    expect(sessionEndAction({ status: "error" })).toBe("terminate");
    expect(sessionEndAction({ status: "exited" })).toBe("delete");
  });
});

describe("inspectorActions on the sheet", () => {
  it("lists every tile for a live chat session with a terminal pane", () => {
    expect(ids()).toEqual(["switch", "terminal", "files", "settings", "rename", "pin", "refresh", "terminate"]);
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

  it("offers files only where they exist", () => {
    expect(ids({ hasFiles: false })).not.toContain("files");
  });

  it("puts Reconnect before the end tile, only for a stopped session that can be brought back", () => {
    const exited = { status: "exited", pinned_at: null } as const;
    expect(ids()).not.toContain("reconnect");
    expect(ids({ session: exited, dormant: true }).slice(-2)).toEqual(["reconnect", "delete"]);
    expect(inspectorActions(options({ session: exited, dormant: true })).main.at(-2)).toEqual({ id: "reconnect", label: "Reconnect" });
  });

  it("ends a live session by terminating it and a stopped one by deleting its transcript, as the last tile", () => {
    const end = (overrides?: Partial<InspectorActionOptions>) => inspectorActions(options(overrides)).main.at(-1);
    expect(end()).toEqual({ id: "terminate", label: "Terminate", danger: true });
    expect(end({ session: { status: "exited", pinned_at: null } })).toEqual({
      id: "delete",
      label: "Delete transcript",
      danger: true,
    });
  });

  it("has no foot", () => {
    expect(inspectorActions(options()).foot).toBeNull();
  });
});

describe("inspectorActions in the side pane", () => {
  const pane = (overrides?: Partial<InspectorActionOptions>) => inspectorActions(options({ surface: "pane", ...overrides }));

  it("lists no tiles, since Settings is a tab and Schedule is the composer's", () => {
    expect(pane().main).toEqual([]);
  });

  it("keeps Reconnect and the end action at the foot", () => {
    expect(pane().foot).toEqual({ reconnect: null, end: { id: "terminate", label: "Terminate", danger: true } });
    expect(pane({ dormant: true }).foot?.reconnect).toEqual({ id: "reconnect", label: "Reconnect" });
    expect(pane({ session: { status: "exited", pinned_at: null } }).foot?.end).toEqual({
      id: "delete",
      label: "Delete transcript",
      danger: true,
    });
  });
});
