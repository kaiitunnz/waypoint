import { beforeEach, describe, expect, it, vi } from "vitest";

import { fetchSessionHistory } from "./api";
import {
  applySessionState,
  clearSessionHistory,
  forgetHistorySession,
  openHistoryEntry,
  readHistoryEntry,
  revalidateHistoryEntry,
} from "./sessionHistory";
import type { SessionRecord } from "./types";

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  fetchSessionHistory: vi.fn(),
}));

const HOST = "http://host";

const session = (id: string, minute: number, overrides: Partial<SessionRecord> = {}): SessionRecord =>
  ({
    id,
    title: id,
    status: "exited",
    source: "managed",
    last_event_at: `2026-11-25T10:${String(minute).padStart(2, "0")}:00Z`,
    ...overrides,
  }) as SessionRecord;

// The server's history: newest first, paged.
let server: SessionRecord[] = [];

beforeEach(() => {
  clearSessionHistory(HOST);
  server = [6, 5, 4, 3, 2, 1].map((n) => session(`old-${n}`, n));
  vi.mocked(fetchSessionHistory).mockImplementation(async (_host, _token, { cursor, limit = 20 } = {}) => {
    const from = cursor ? Number(cursor) : 0;
    const page = server.slice(from, from + limit);
    const has_more = from + page.length < server.length;
    return { sessions: page, has_more, cursor: has_more ? String(from + page.length) : null, total: server.length };
  });
});

const open = async (withItems: boolean, pageSize = 20) => {
  const key = openHistoryEntry(HOST, "", [], withItems);
  await revalidateHistoryEntry(key, "token", "r1", pageSize);
  const total = () => readHistoryEntry(key)?.total;
  const ids = () => readHistoryEntry(key)?.items?.map((s) => s.id);
  return { key, total, ids };
};

describe("a count-only view", () => {
  it("does not count a session again when its state changes", async () => {
    const view = await open(false);
    expect(view.total()).toBe(6);
    // What a usage refresh or a read marker sends for sessions already in history.
    for (const s of server.slice(0, 3)) applySessionState(HOST, { ...s, title: `${s.title} read` });
    applySessionState(HOST, server[0]);
    expect(view.total()).toBe(6);
  });

  it("counts a session that exited once after a reread", async () => {
    const view = await open(false);
    const exited = session("new", 9);
    server = [exited, ...server];
    applySessionState(HOST, exited);
    await revalidateHistoryEntry(view.key, "token", "r2", 20);
    expect(view.total()).toBe(7);
    applySessionState(HOST, exited);
    expect(view.total()).toBe(7);
  });

  it("drops a deleted session at the reread", async () => {
    const view = await open(false);
    server = server.slice(1);
    forgetHistorySession(HOST, "old-6");
    await revalidateHistoryEntry(view.key, "token", "r2", 20);
    expect(view.total()).toBe(5);
  });
});

describe("a view holding every row", () => {
  it("adds and counts a session that exits, once", async () => {
    const view = await open(true);
    const exited = session("new", 9);
    applySessionState(HOST, exited);
    applySessionState(HOST, exited);
    expect(view.total()).toBe(7);
    expect(view.ids()?.[0]).toBe("new");
  });

  it("does not count an update of a row it holds, and counts its deletion", async () => {
    const view = await open(true);
    applySessionState(HOST, { ...server[2], title: "renamed" });
    expect(view.total()).toBe(6);
    forgetHistorySession(HOST, "old-4");
    expect(view.total()).toBe(5);
    expect(view.ids()).not.toContain("old-4");
  });
});

describe("a view holding only the first page", () => {
  it("shows a session that came to the top without counting it", async () => {
    const view = await open(true, 3);
    expect(view.ids()).toEqual(["old-6", "old-5", "old-4"]);
    // `old-2` is in the total already; an update moved it into the loaded rows.
    applySessionState(HOST, session("old-2", 9));
    expect(view.ids()?.[0]).toBe("old-2");
    expect(view.total()).toBe(6);
  });

  it("leaves an older session for a later page", async () => {
    const view = await open(true, 3);
    applySessionState(HOST, session("old-1", 1));
    expect(view.ids()).toEqual(["old-6", "old-5", "old-4"]);
    expect(view.total()).toBe(6);
  });
});
