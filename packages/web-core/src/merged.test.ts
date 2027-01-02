import { describe, expect, it } from "vitest";

import {
  AWAY_AFTER_MS,
  askSessionKeys,
  appendExited,
  mergeAsks,
  mergeExited,
  mergeQueues,
  mergeSections,
  resolveRouteServer,
  rankRows,
  rowKey,
  serverSuffix,
  searchRows,
  serversButton,
  serverStanding,
  serverTime,
  serverTrouble,
  sessionRow,
  sessionsByServer,
  staleWord,
  standingStale,
  sumCounts,
  type ServerTag,
  type StandingInput,
} from "./merged";
import type { QueueEntry } from "./needsYou";
import type { PendingAsk, SessionRecord } from "./types";

const HOUR = 3_600_000;
const NOON = Date.parse("2026-12-01T12:00:00Z");

const server = (key: string, offset = 0): ServerTag => ({ key, ref: `id-${key}`, name: key, host: `http://${key}:1`, offset });
// `b`'s clock is five hours behind `a`'s.
const A = server("a");
const B = server("b", -5 * HOUR);

// A session whose server wrote `minutes` past noon by its own clock.
const session = (id: string, minutes: number, extra: Partial<SessionRecord> = {}) =>
  ({
    id,
    title: id,
    status: "running",
    last_event_at: new Date(NOON + minutes * 60_000).toISOString(),
    pinned_at: null,
    cwd: "/work",
    backend: "codex",
    ...extra,
  }) as SessionRecord;

// One written by `server` at `minutes` past noon of this client's clock.
const written = (from: ServerTag, id: string, minutes: number, extra: Partial<SessionRecord> = {}) =>
  sessionRow(from, session(id, minutes + from.offset / 60_000, extra));

const names = (rows: { server: ServerTag; session: SessionRecord }[]) => rows.map((row) => `${row.server.key}:${row.session.id}`);

describe("merged sessions", () => {
  it("orders by this client's clock, whatever each server's says", () => {
    const rows = [written(A, "older", -10), written(B, "newest", 5), written(A, "newer", 1), written(B, "oldest", -20)];

    expect(names(mergeSections(rows, new Set()).live)).toEqual(["b:newest", "a:newer", "a:older", "b:oldest"]);
  });

  it("keeps two servers' sessions of one id apart, asks and all", () => {
    const rows = [written(A, "same", 2), written(B, "same", 1)];

    const sections = mergeSections(rows, new Set([rowKey("a", "same")]));

    expect(names(sections.live)).toEqual(["b:same"]);
    expect(names(searchRows(rows, "same").rest)).toEqual(["a:same", "b:same"]);
    const ranked = rankRows(rows, new Set([rowKey("b", "same")]), "same or nothing");
    expect(ranked.map((entry) => `${entry.section}:${entry.item.server.key}`)).toEqual(["needs:b", "live:a"]);
    // Of two of one id in one section, an alternative can match just one.
    const titled = [written(A, "same", 2, { title: "alpha" }), written(B, "same", 1, { title: "beta" })];
    expect(rankRows(titled, new Set(), "beta or nothing").map((entry) => entry.item.server.key)).toEqual(["b"]);
  });

  it("splits one server's sessions as its own list does", () => {
    const list = [
      session("pinned", 1, { pinned_at: new Date(NOON).toISOString() }),
      session("gone", 2, { status: "exited" }),
      session("live", 3),
      session("later", 4),
      session("held", 5, { status: "exited", pinned_at: new Date(NOON).toISOString() }),
    ];

    const merged = mergeSections(list.map((item) => sessionRow(A, item)), new Set());

    const ids = (rows: { session: SessionRecord }[]) => rows.map((row) => row.session.id);
    expect(ids(merged.pinned)).toEqual(["pinned"]);
    expect(ids(merged.live)).toEqual(["later", "live"]);
    expect(ids(merged.pinnedExited)).toEqual(["held"]);
    expect(ids(merged.exited)).toEqual(["gone"]);
  });
});

const exited = (from: ServerTag, id: string, minutes: number, extra: Partial<SessionRecord> = {}) =>
  written(from, id, minutes, { status: "exited", ...extra });

describe("rows by server", () => {
  it("keeps each server's sessions apart, in the order given", () => {
    const a = server("a");
    const b = server("b");
    const session = (id: string) => ({ id, last_event_at: "2026-12-01T12:00:00Z", pinned_at: null }) as SessionRecord;
    const grouped = sessionsByServer([sessionRow(a, session("2")), sessionRow(b, session("1")), sessionRow(a, session("1"))]);
    expect([...grouped].map(([key, sessions]) => [key, sessions.map((held) => held.id)])).toEqual([
      ["a", ["2", "1"]],
      ["b", ["1"]],
    ]);
  });
});

describe("merged exited sessions", () => {
  it("shows the newest of every server, pinned first, and sums the totals", () => {
    const merged = mergeExited(
      [
        { rows: [exited(A, "a1", -1), exited(A, "a2", -30)], total: 12 },
        { rows: [exited(B, "kept", -99, { pinned_at: new Date(NOON).toISOString() }), exited(B, "b1", -10)], total: 3 },
      ],
      3,
    );

    expect(names(merged.rows)).toEqual(["b:kept", "a:a1", "b:b1"]);
    expect(merged.total).toBe(15);
  });

  it("orders pins by when they were made, whatever each server's clock says", () => {
    const pinnedAt = (from: ServerTag, minutes: number) => new Date(NOON + minutes * 60_000 + from.offset).toISOString();
    const rows = [
      exited(A, "earlier", 1, { pinned_at: pinnedAt(A, -10) }),
      exited(B, "later", 2, { pinned_at: pinnedAt(B, -5) }),
    ];

    expect(names(mergeExited([{ rows, total: 2 }], 2).rows)).toEqual(["b:later", "a:earlier"]);
    expect(names(mergeSections(rows, new Set()).pinnedExited)).toEqual(["b:later", "a:earlier"]);
  });

  it("follows the switcher's rows with the older ones, each server's own once", () => {
    const ranked = rankRows([written(A, "same", 2), written(B, "live", 1)], new Set(), "");

    const all = appendExited(ranked, [exited(A, "same", -1), exited(B, "same", -2)]);

    expect(all.map((entry) => `${entry.section}:${entry.item.server.key}:${entry.item.session.id}`)).toEqual([
      "live:a:same",
      "live:b:live",
      "exited:b:same",
    ]);
  });

  it("ranks unpinned exited rows newest first, whichever server holds them", () => {
    const rows = [exited(A, "older", -30), exited(B, "newer", -5), exited(A, "newest", -1)];

    expect(names(rankRows(rows, new Set(), "").map((entry) => entry.item))).toEqual(["a:newest", "b:newer", "a:older"]);
  });

  it("holds nothing back for a server not yet read", () => {
    const merged = mergeExited([{ rows: [exited(A, "a1", -1)], total: 1 }, { rows: [], total: 0 }], 10);

    expect(names(merged.rows)).toEqual(["a:a1"]);
  });
});

const ask = (sessionId: string, minutes: number, sequence = 1) =>
  ({ id: `approval:${sessionId}:1`, session_id: sessionId, sequence, created_at: new Date(NOON + minutes * 60_000).toISOString() }) as PendingAsk;

describe("merged asks and queue", () => {
  it("lists asks oldest first across clocks, named by server", () => {
    const merged = mergeAsks([
      { server: A, asks: [ask("s", -1), ask("t", 10)] },
      { server: B, asks: [ask("s", -295)] },
    ]);

    // B's ask was written at 12:05 by this client's clock.
    expect(merged.map((row) => `${row.server.key}:${row.ask.session_id}`)).toEqual(["a:s", "b:s", "a:t"]);
    expect(askSessionKeys(merged)).toEqual(new Set(["a/s", "b/s", "a/t"]));
  });

  it("orders the queue newest first, the answered last", () => {
    const entry = (key: string, minutes: number) =>
      ({ source: "inbox", key, routeId: key, time: new Date(NOON + minutes * 60_000).toISOString(), item: {} }) as QueueEntry;
    const answered = { ...entry("gate", 60), source: "board", answered: true, gate: {} } as unknown as QueueEntry;

    const merged = mergeQueues([
      { server: A, entries: [entry("same", -1), answered] },
      { server: B, entries: [entry("same", -298)] },
    ]);

    expect(merged.map((row) => row.key)).toEqual(["b/same", "a/same", "a/gate"]);
  });

  it("sums what waits on the human", () => {
    expect(
      sumCounts([
        { all: 3, sessions: 1, inbox: 2, board: 0 },
        { all: 2, sessions: 0, inbox: 1, board: 1 },
      ]),
    ).toEqual({ all: 5, sessions: 1, inbox: 3, board: 1 });
  });
});

const standing = (extra: Partial<StandingInput>) =>
  serverStanding({ open: false, reached: false, downMs: 0, url: "http://build-box:1", pageProtocol: "http", ...extra });

describe("a server's standing", () => {
  it("is loading until reached, and away once its socket stays closed", () => {
    expect(standing({})).toBe("loading");
    expect(standing({ downMs: AWAY_AFTER_MS })).toBe("away");
    expect(standing({ reached: true, downMs: 1_000 })).toBe("online");
    expect(standing({ reached: true, downMs: AWAY_AFTER_MS })).toBe("away");
    expect(standing({ open: true, reached: true })).toBe("online");
  });

  it("says why a browser cannot call it", () => {
    expect(standing({ downMs: AWAY_AFTER_MS, pageProtocol: "https" })).toBe("needs-https");
  });

  it("calls only a server that has stopped answering stale", () => {
    expect(["online", "loading", "away", "needs-https", "signed-out"].map((value) => standingStale(value as never))).toEqual([
      false,
      false,
      true,
      true,
      true,
    ]);
  });
});

describe("resolveRouteServer", () => {
  const saved = (key: string, id: string | null, token = "t") => ({ key, id, token });
  const servers = [saved("k1", "alpha"), saved("k2", null), saved("k3", "gamma", "")];
  const never = () => false;

  it("finds the server a link names, by its id or by the device's key", () => {
    expect(resolveRouteServer("alpha", servers, "k2", never)).toEqual({ status: "found", server: servers[0] });
    expect(resolveRouteServer("k2", servers, "k1", never)).toEqual({ status: "found", server: servers[1] });
    // Signed out, it is still the one the link names.
    expect(resolveRouteServer("gamma", servers, "k1", never)).toEqual({ status: "found", server: servers[2] });
  });

  it("opens a link that names none on the tab's server, signed out or not", () => {
    expect(resolveRouteServer(null, servers, "k3", never)).toEqual({ status: "found", server: servers[2] });
    expect(resolveRouteServer("", servers, "k1", never)).toEqual({ status: "found", server: servers[0] });
    expect(resolveRouteServer(null, servers, null, never)).toEqual({ status: "unknown" });
  });

  it("keeps the server a page holds, signed out or not, until the link names another", () => {
    // The tab has since moved to another server.
    expect(resolveRouteServer(null, servers, "k1", never, "k3")).toEqual({ status: "found", server: servers[2] });
    expect(resolveRouteServer("alpha", servers, "k2", never, "k1")).toEqual({ status: "found", server: servers[0] });
    expect(resolveRouteServer("alpha", servers, "k3", never, "k3")).toEqual({ status: "found", server: servers[0] });
    // A server held that has left the list holds nothing.
    expect(resolveRouteServer(null, servers, "k1", never, "gone")).toEqual({ status: "found", server: servers[0] });
  });

  it("looks no further for a server this device does not know", () => {
    expect(resolveRouteServer("delta", servers, "k1", never)).toEqual({ status: "unknown" });
  });

  it("waits while a server without an id may still say the one the link names", () => {
    expect(resolveRouteServer("delta", servers, "k1", (server) => server.key === "k2")).toEqual({ status: "pending" });
    // A server signed out of says nothing, and one with an id has said it.
    const asked = resolveRouteServer("delta", [servers[0], servers[2]], "k1", () => true);
    expect(asked).toEqual({ status: "unknown" });
  });
});

describe("naming a server", () => {
  it("says it after what stands beside it", () => {
    expect(serverSuffix("build-box", true)).toBe(" @ build-box");
    expect(serverSuffix("build-box", false)).toBe("@ build-box");
  });

  it("gives the word a row of a server not heard from says in place of its state", () => {
    expect([staleWord("online"), staleWord("loading")]).toEqual([null, null]);
    expect([staleWord("away"), staleWord("needs-https"), staleWord("signed-out")]).toEqual(["Away", "Away", "Signed out"]);
  });
});

describe("a server not heard from", () => {
  it("says what is wrong with it and what helps", () => {
    expect([serverTrouble("online", "a"), serverTrouble("loading", "a")]).toEqual([null, null]);
    expect(serverTrouble("away", "a")).toEqual({ word: "Not answering", sentence: "a is not answering.", action: "retry" });
    expect(serverTrouble("signed-out", "a")).toMatchObject({ word: "Signed out", action: "sign-in" });
    expect(serverTrouble("needs-https", "a")).toMatchObject({ word: "Needs https", action: "edit" });
  });
});

describe("the server button", () => {
  const up = (name: string) => ({ name, standing: "online" as const });
  const away = (name: string) => ({ name, standing: "away" as const });

  it("says how many servers are shown", () => {
    const all = serversButton([up("a"), up("b"), up("c")], 3);
    expect(all).toMatchObject({ label: "All servers", lamp: false, unavailable: 0, spoken: "All servers" });
    expect(serversButton([up("a"), up("b")], 3)).toMatchObject({ label: "2 of 3 servers", short: "2 of 3" });
    expect(serversButton([up("a")], 3).short).toBe("a");
    expect(serversButton([up("a")], 3)).toMatchObject({ label: "a", lamp: true, spoken: "a" });
  });

  it("counts the shown servers whose rows are old", () => {
    const button = serversButton([up("a"), away("b"), { name: "c", standing: "signed-out" }], 3);
    expect(button).toMatchObject({ unavailable: 2, counted: true, spoken: "All servers, 2 unavailable" });
    expect(serversButton([up("a"), { name: "b", standing: "loading" }], 2).unavailable).toBe(0);
  });

  it("names one server shown alone and not there, with no number and no lamp", () => {
    const button = serversButton([away("build-box")], 3);
    expect(button).toMatchObject({ label: "build-box", lamp: false, unavailable: 1, counted: false, spoken: "build-box, away" });
  });

  it("reads a server's clock from this one's", () => {
    expect(serverTime(server("a", 5 * HOUR), NOON)).toBe(NOON + 5 * HOUR);
  });
});
