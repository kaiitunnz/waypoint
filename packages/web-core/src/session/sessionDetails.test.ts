import { afterEach, describe, expect, it, vi } from "vitest";

import type { SessionRecord } from "../types";
import { sessionDetails } from "./sessionDetails";

const session = (overrides: Partial<SessionRecord> = {}): SessionRecord =>
  ({
    id: "claude_code-0000abcd",
    backend: "claude_code",
    source: "managed",
    transport: "claude_tty",
    title: "Fix the retry loop",
    cwd: "/home/me/waypoint",
    status: "idle",
    created_at: "2026-11-28T09:11:00",
    transport_state: {},
    args: [],
    config_overrides: [],
    ...overrides,
  }) as SessionRecord;

const ids = (rows: ReturnType<typeof sessionDetails>) => rows.map((row) => row.id);
const row = (rows: ReturnType<typeof sessionDetails>, id: string) => rows.find((entry) => entry.id === id);

describe("sessionDetails", () => {
  it("lists the session id first, and the folder, as machine strings", () => {
    const rows = sessionDetails(session());
    expect(rows[0]).toMatchObject({ id: "session", value: "claude_code-0000abcd", kind: "machine" });
    expect(row(rows, "folder")).toMatchObject({ value: "/home/me/waypoint", kind: "machine" });
  });

  it("orders the facts as the inspector shows them", () => {
    const rows = sessionDetails(
      session({
        transport_state: { thread_id: "thr-1" },
        resolved_model: "claude-opus-4-8",
        model: "opus",
        effort: "high",
        account_profile_label: "Work",
        launch_target_id: "remote-2",
        worktree_path: "/home/me/wt",
        branch: "fix/retry-loop",
      }),
    );
    expect(ids(rows)).toEqual([
      "session",
      "thread",
      "folder",
      "agent",
      "interface",
      "model",
      "effort",
      "profile",
      "host",
      "source",
      "created",
      "worktree",
      "branch",
    ]);
  });

  it("leaves out a fact the session lacks", () => {
    const rows = sessionDetails(session());
    expect(ids(rows)).not.toContain("thread");
    expect(ids(rows)).not.toContain("effort");
    expect(ids(rows)).not.toContain("profile");
    expect(ids(rows)).not.toContain("worktree");
    expect(ids(rows)).not.toContain("branch");
  });

  it("shows a worktree launch's one folder as the Worktree, and a separate worktree as its own row", () => {
    const same = sessionDetails(session({ cwd: "/home/me/wt", worktree_path: "/home/me/wt" }));
    expect(ids(same)).not.toContain("worktree");
    expect(row(same, "folder")).toMatchObject({ label: "Worktree", value: "/home/me/wt", kind: "machine" });

    const apart = sessionDetails(session({ cwd: "/home/me/waypoint/src", worktree_path: "/home/me/waypoint" }));
    expect(row(apart, "folder")).toMatchObject({ label: "Folder", value: "/home/me/waypoint/src" });
    expect(row(apart, "worktree")).toMatchObject({ label: "Worktree", value: "/home/me/waypoint" });

    expect(row(sessionDetails(session()), "folder")?.label).toBe("Folder");
  });

  it("reads the thread id from the transport state only when it is text", () => {
    const thread = (transportState: SessionRecord["transport_state"]) => row(sessionDetails(session({ transport_state: transportState })), "thread")?.value;
    expect(thread({ thread_id: "t-9" })).toBe("t-9");
    expect(thread({ thread_id: 7 })).toBeUndefined();
    expect(thread({ thread_id: "" })).toBeUndefined();
    expect(thread({})).toBeUndefined();
  });

  it("labels a confirmed model by the one that ran, and an unconfirmed one as such", () => {
    const confirmed = row(sessionDetails(session({ resolved_model: "claude-opus-4-8", model: "opus" })), "model");
    expect(confirmed?.note).toBeUndefined();
    expect(confirmed?.value).toMatch(/Opus/);

    const selected = row(sessionDetails(session({ model: "opus", resolved_model: null })), "model");
    expect(selected).toMatchObject({ value: "Opus", note: "unconfirmed" });

    expect(row(sessionDetails(session({ model: null, resolved_model: null })), "model")).toBeUndefined();
  });

  it("names a run that reports the alias itself by its family", () => {
    const rows = sessionDetails(session({ resolved_model: "opus", model: "opus[1m]" }));
    expect(row(rows, "model")).toMatchObject({ value: "Opus" });
  });

  it("names the host by its target, else the target id, else Local", () => {
    expect(row(sessionDetails(session({ launch_target_id: "remote-1" }), { launchTargetName: "Remote 1" }), "host")?.value).toBe("Remote 1");
    expect(row(sessionDetails(session({ launch_target_id: "remote-1" })), "host")?.value).toBe("remote-1");
    expect(row(sessionDetails(session({ launch_target_id: null })), "host")?.value).toBe("Local");
  });

  it("prefers the live branch to the one the session launched on", () => {
    expect(row(sessionDetails(session({ branch: "main" }), { liveBranch: "fix/x" }), "branch")?.value).toBe("fix/x");
    expect(row(sessionDetails(session({ branch: "main" })), "branch")?.value).toBe("main");
  });

  it("calls attached and managed sessions by how they are held", () => {
    expect(row(sessionDetails(session({ source: "managed" })), "source")?.value).toBe("Managed");
    expect(row(sessionDetails(session({ source: "attached_tmux" })), "source")?.value).toBe("Attached");
  });

  it("gives the assistant no folder, and its interface", () => {
    const rows = sessionDetails(session({ source: "assistant" }));
    expect(ids(rows)).not.toContain("folder");
    expect(ids(rows)).toContain("interface");
    expect(row(rows, "source")?.value).toBe("Assistant");
  });

  it("takes the thread id the agent resumes by over the record's", () => {
    const record = session({ source: "assistant", transport_state: { thread_id: "recorded" } });
    expect(row(sessionDetails(record, { threadId: "native" }), "thread")?.value).toBe("native");
    expect(row(sessionDetails(record, { threadId: null }), "thread")?.value).toBe("recorded");
    expect(row(sessionDetails(session({ source: "assistant" }), { threadId: "native" }), "thread")?.value).toBe("native");
  });

  it("shows plain words in sans, and ids, paths and the branch as machine strings", () => {
    const rows = sessionDetails(session({ effort: "high", branch: "main", worktree_path: "/home/me/wt", transport_state: { thread_id: "t" } }));
    for (const id of ["agent", "interface", "effort", "host", "source", "created"]) expect(row(rows, id)?.kind).toBe("text");
    for (const id of ["session", "thread", "folder", "worktree", "branch"]) expect(row(rows, id)?.kind).toBe("machine");
  });

  describe("creation time", () => {
    afterEach(() => vi.useRealTimers());

    it("names the year when it is not the current one", () => {
      vi.useFakeTimers();
      vi.setSystemTime(new Date(2026, 5, 1));
      expect(row(sessionDetails(session({ created_at: "2020-01-02T03:04:00" })), "created")?.value).toBe("Jan 2, 2020, 03:04");
    });

    it("leaves the year out in the current one", () => {
      vi.useFakeTimers();
      vi.setSystemTime(new Date(2026, 5, 1));
      expect(row(sessionDetails(session({ created_at: "2026-01-02T03:04:00" })), "created")?.value).toBe("Jan 2, 03:04");
    });
  });
});
