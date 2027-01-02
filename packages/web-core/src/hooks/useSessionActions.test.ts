import { describe, expect, it, vi } from "vitest";

import { deleteExitedSessions, deleteSession, setSessionPinned } from "../api";
import type { SessionRecord } from "../types";
import { createSessionActions, type FeedMutations } from "./useSessionActions";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  deleteExitedSessions: vi.fn(),
  deleteSession: vi.fn(),
  setSessionPinned: vi.fn(),
}));

const feed = (): FeedMutations => ({ upsertSession: vi.fn(), removeSessions: vi.fn(), patchSession: vi.fn() });

describe("createSessionActions", () => {
  it("acts on the server it was made for, and on that server's list", async () => {
    // Two servers can hold the same session id.
    const here = feed();
    const there = feed();
    createSessionActions("http://here", "here-token", here, vi.fn());
    const actions = createSessionActions("http://there", "there-token", there, vi.fn());
    const pinned = { id: "s1", status: "idle", pinned_at: "2027-01-01T00:00:00Z" } as SessionRecord;
    vi.mocked(setSessionPinned).mockResolvedValue(pinned);

    await actions.setPinned("s1", true);
    await actions.remove("s1");
    await actions.removeExited();

    expect(setSessionPinned).toHaveBeenCalledWith("http://there", "there-token", "s1", true);
    expect(deleteSession).toHaveBeenCalledWith("http://there", "there-token", "s1");
    expect(deleteExitedSessions).toHaveBeenCalledWith("http://there", "there-token");
    expect(there.upsertSession).toHaveBeenCalledWith(pinned);
    expect(there.removeSessions).toHaveBeenCalledTimes(2);
    expect(here.upsertSession).not.toHaveBeenCalled();
    expect(here.removeSessions).not.toHaveBeenCalled();
  });
});
