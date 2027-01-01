import { beforeEach, describe, expect, it, vi } from "vitest";

import { fetchEvents } from "../api";
import { unsentStore, type UnsentMessage } from "../session/unsentStore";
import { ev } from "../test-helpers";
import { reconcileUnsent } from "./useUnsentMessages";

vi.mock("../api", async (original) => ({ ...(await original<typeof import("../api")>()), fetchEvents: vi.fn() }));

const HOST = "http://127.0.0.1:8797";

const lost = (id: string, afterId: number | null): UnsentMessage => ({
  id,
  text: "run the tests",
  shell: false,
  at: Date.now(),
  afterId,
  afterSequence: afterId,
  files: 0,
});

function keep(sessionId: string, message: UnsentMessage) {
  unsentStore.begin(HOST, sessionId, message);
  unsentStore.keep(HOST, sessionId, message.id);
}

describe("reconcileUnsent", () => {
  beforeEach(() => vi.mocked(fetchEvents).mockReset());

  it("asks nothing where nothing is unsent", async () => {
    await reconcileUnsent(HOST, "t", "none");
    expect(fetchEvents).not.toHaveBeenCalled();
  });

  it("asks after the oldest and drops only what arrived", async () => {
    keep("s", lost("a", 9));
    keep("s", lost("b", 4));
    const arrived = { ...ev(12, "user_input", "run the tests"), metadata: { client_id: "a" } };
    vi.mocked(fetchEvents).mockResolvedValue({ events: [arrived] } as unknown as Awaited<ReturnType<typeof fetchEvents>>);
    await reconcileUnsent(HOST, "t", "s");
    expect(fetchEvents).toHaveBeenCalledWith(HOST, "t", "s", { afterId: 4, signal: undefined });
    expect(unsentStore.list(HOST, "s").map((message) => message.id)).toEqual(["b"]);
  });

  it("asks from the start for one sent to an empty transcript", async () => {
    keep("fresh", lost("c", null));
    vi.mocked(fetchEvents).mockResolvedValue({ events: [] } as unknown as Awaited<ReturnType<typeof fetchEvents>>);
    await reconcileUnsent(HOST, "t", "fresh");
    expect(fetchEvents).toHaveBeenCalledWith(HOST, "t", "fresh", { afterId: 0, signal: undefined });
  });
});
