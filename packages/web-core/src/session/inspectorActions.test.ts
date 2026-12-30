import { describe, expect, it } from "vitest";

import { assistantOffers, canReconnect, inspectorActions, sessionMenuActions, type InspectorActionOptions } from "./inspectorActions";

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

describe("the end of an ordinary session", () => {
  it("terminates a live or errored one and deletes a stopped one", () => {
    const end = (status: "running" | "error" | "exited") => sessionMenuActions({ status, pinned_at: null }, false).tail.map((action) => action.id);
    expect(end("running")).toEqual(["terminate"]);
    expect(end("error")).toEqual(["terminate"]);
    expect(end("exited")).toEqual(["delete"]);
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
    expect(pane().foot).toEqual({ reconnect: null, clear: null, end: { id: "terminate", label: "Terminate", tone: "danger" } });
    expect(pane({ dormant: true }).foot?.reconnect).toEqual({ id: "reconnect", label: "Reconnect" });
    expect(pane({ session: exited }).foot?.end).toEqual({ id: "delete", label: "Delete", tone: "danger" });
  });
});

describe("assistantOffers", () => {
  const revivable = { supportsReattach: true };

  it("drops Reconnect once the thread is live, and where it cannot be revived", () => {
    expect(assistantOffers("reconnect", { status: "exited" }, revivable)).toBe(true);
    expect(assistantOffers("reconnect", { status: "error" }, revivable)).toBe(true);
    for (const status of ["starting", "running", "idle", "waiting_input"] as const) expect(assistantOffers("reconnect", { status }, revivable)).toBe(false);
    expect(assistantOffers("reconnect", { status: "exited" }, { supportsReattach: false })).toBe(false);
  });

  it("drops Terminate once the assistant has exited, and always offers Clear context", () => {
    expect(assistantOffers("terminate", { status: "running" }, revivable)).toBe(true);
    expect(assistantOffers("terminate", { status: "exited" }, revivable)).toBe(false);
    for (const status of ["running", "exited", "error"] as const) expect(assistantOffers("clear", { status }, revivable)).toBe(true);
  });
});

describe("the assistant's actions", () => {
  const revivable = { supportsReattach: true };
  const lost = { supportsReattach: false };
  const running = { status: "running", pinned_at: "2026-12-01T00:00:00Z" } as const;
  const errored = { status: "error", pinned_at: null } as const;
  const names = (actions: { id: string }[]) => actions.map((action) => action.id);
  const sheet = (session: InspectorActionOptions["session"], assistant = revivable) => ids({ session, assistant });
  const foot = (session: InspectorActionOptions["session"], assistant = revivable) => {
    const { reconnect, clear, end } = inspectorActions(options({ surface: "pane", session, assistant })).foot!;
    return [reconnect?.id ?? null, clear?.id ?? null, end?.id ?? null];
  };

  it("while running: no rename, pin or delete, and Clear context before Terminate", () => {
    expect(sheet(running)).toEqual(["switch", "new", "terminal", "files", "workspace", "settings", "refresh", "clear", "terminate"]);
    expect(foot(running)).toEqual([null, "clear", "terminate"]);
  });

  it("stopped, with a thread the agent can revive: Reconnect, and neither Terminate nor Delete", () => {
    expect(sheet(exited)).toEqual(["switch", "new", "terminal", "files", "workspace", "settings", "refresh", "reconnect", "clear"]);
    expect(foot(exited)).toEqual(["reconnect", "clear", null]);
  });

  it("stopped, with a thread the agent cannot revive: only Clear context replaces it", () => {
    expect(sheet(exited, lost)).not.toContain("reconnect");
    expect(foot(exited, lost)).toEqual([null, "clear", null]);
  });

  it("in error: Reconnect where supported, and Terminate still", () => {
    expect(foot(errored)).toEqual(["reconnect", "clear", "terminate"]);
    expect(foot(errored, lost)).toEqual([null, "clear", "terminate"]);
  });

  it("orders its menu: Settings, then the screen's own, then Clear context and Terminate", () => {
    const menu = sessionMenuActions(running, false, revivable);
    expect(names(menu.lead)).toEqual(["settings"]);
    expect(names(menu.tail)).toEqual(["clear", "terminate"]);
    expect(names(sessionMenuActions(exited, false, revivable).tail)).toEqual(["clear"]);
  });
});

describe("sessionMenuActions for a session", () => {
  it("keeps pin, rename and settings, and ends in Terminate or Delete", () => {
    const live = sessionMenuActions({ status: "idle", pinned_at: null }, false);
    expect(live.lead.map((action) => action.id)).toEqual(["pin", "rename", "settings"]);
    expect(live.tail.map((action) => action.id)).toEqual(["terminate"]);
    expect(sessionMenuActions({ status: "exited", pinned_at: "2026-12-01T00:00:00Z" }, false).lead[0].id).toBe("unpin");
    expect(sessionMenuActions(exited, false).tail.map((action) => action.id)).toEqual(["delete"]);
  });

  it("offers Fork… after Settings where the session can fork, and never for the assistant", () => {
    const lead = (assistant?: { supportsReattach: boolean }) => sessionMenuActions(exited, true, assistant).lead.map((action) => action.id);
    expect(lead()).toEqual(["pin", "rename", "settings", "fork"]);
    expect(lead({ supportsReattach: true })).toEqual(["settings"]);
  });
});

describe("canReconnect", () => {
  it("follows the send that would restart a session, and the thread the assistant's agent revives", () => {
    expect(canReconnect({ status: "exited" }, true)).toBe(true);
    expect(canReconnect({ status: "exited" }, false)).toBe(false);
    expect(canReconnect({ status: "error" }, false, { supportsReattach: true })).toBe(true);
    expect(canReconnect({ status: "exited" }, true, { supportsReattach: false })).toBe(false);
    expect(canReconnect({ status: "idle" }, false, { supportsReattach: true })).toBe(false);
  });
});
