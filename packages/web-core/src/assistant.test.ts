import { describe, expect, it, vi } from "vitest";

import {
  assistantMoved,
  assistantRowIds,
  assistantSettingsSource,
  assistantStrip,
  assistantThreadOption,
  canResumeAssistantThread,
  isAssistantAction,
  lifecycleQuestion,
  offersStarterPrompts,
  replacementQuestion,
  threadTimestamp,
} from "./assistant";
import { claudeTtyCatalog, ev } from "./test-helpers";
import type { BackendDescriptor } from "./types";

describe("threadTimestamp", () => {
  it("keeps an ISO string and reads epoch seconds or milliseconds", () => {
    expect(threadTimestamp("2026-12-01T10:00:00Z")).toBe("2026-12-01T10:00:00Z");
    expect(threadTimestamp(1_700_000_000)).toBe("2023-11-14T22:13:20.000Z");
    expect(threadTimestamp(1_700_000_000_000)).toBe("2023-11-14T22:13:20.000Z");
    expect(threadTimestamp(null)).toBe("");
    expect(threadTimestamp(Number.NaN)).toBe("");
  });

  it("names a thread without a title by its id", () => {
    expect(assistantThreadOption({ id: "t1" })).toEqual({ id: "t1", title: "t1", updatedAt: "", preview: null });
  });
});

describe("the list's view of the assistant", () => {
  it("is every row whose source is the assistant", () => {
    expect(assistantRowIds([{ id: "a", source: "assistant" }, { id: "b", source: "managed" }])).toEqual(["a"]);
  });

  it("has moved when it names another, loses this one, or names one where none was known", () => {
    expect(assistantMoved("a", ["a"])).toBe(false);
    expect(assistantMoved("a", ["b"])).toBe(true);
    expect(assistantMoved("a", ["a", "b"])).toBe(true);
    expect(assistantMoved("a", [])).toBe(true);
    expect(assistantMoved(null, ["b"])).toBe(true);
    expect(assistantMoved(null, [])).toBe(false);
  });
});

describe("offersStarterPrompts", () => {
  const idle = { status: "idle" } as const;
  const fresh = { loaded: true, events: [], hasOlder: false, pending: 0 };

  it("offers them over the agent's launch notes, until something is said", () => {
    expect(offersStarterPrompts(idle, fresh)).toBe(true);
    expect(offersStarterPrompts(idle, { ...fresh, events: [ev(1, "system_note", "Claude TUI session started")] })).toBe(true);
    for (const kind of ["user_input", "agent_output", "tool_call"] as const) expect(offersStarterPrompts(idle, { ...fresh, events: [ev(1, kind)] })).toBe(false);
  });

  it("waits for the transcript, and counts an older page and a message on its way", () => {
    expect(offersStarterPrompts(idle, { ...fresh, loaded: false })).toBe(false);
    expect(offersStarterPrompts(idle, { ...fresh, hasOlder: true })).toBe(false);
    expect(offersStarterPrompts(idle, { ...fresh, pending: 1 })).toBe(false);
  });

  it("offers none to a stopped assistant", () => {
    expect(offersStarterPrompts({ status: "exited" }, fresh)).toBe(false);
    expect(offersStarterPrompts({ status: "error" }, fresh)).toBe(false);
  });
});

describe("canResumeAssistantThread", () => {
  const backends = [
    { id: "both", capabilities: { supports_thread_discovery: true, supports_thread_import: true } },
    { id: "list-only", capabilities: { supports_thread_discovery: true, supports_thread_import: false } },
  ] as unknown as BackendDescriptor[];

  it("needs discovery and import", () => {
    expect(canResumeAssistantThread(backends, "both")).toBe(true);
    expect(canResumeAssistantThread(backends, "list-only")).toBe(false);
    expect(canResumeAssistantThread(backends, "unknown")).toBe(false);
  });
});

describe("assistantSettingsSource", () => {
  it("sends a switch and an attach with the account and usage source", async () => {
    const reset = vi.fn().mockResolvedValue(null);
    const attach = vi.fn().mockResolvedValue(null);
    const listThreads = vi.fn().mockResolvedValue([]);
    const source = assistantSettingsSource({ reset, attach, listThreads }, [], claudeTtyCatalog({}));
    await source.onSwitchBackend("codex", "tmux", null, { usage_limit_source: "plugin" });
    await source.onAttachThread("codex", "t1", "work");
    expect(reset).toHaveBeenCalledWith({ backend: "codex", transport: "tmux", account_profile_id: null, usage_limit_source: "plugin" });
    expect(attach).toHaveBeenCalledWith({ backend: "codex", thread_id: "t1", account_profile_id: "work" });
    expect(source.listThreads).toBe(listThreads);
  });
});

describe("lifecycleQuestion", () => {
  it("asks before clearing, terminating and reconnecting", () => {
    expect(lifecycleQuestion("clear", { supportsReattach: true, filesWaiting: false })).toMatchObject({ confirmLabel: "Clear context", tone: "primary" });
    expect(lifecycleQuestion("terminate", { supportsReattach: true, filesWaiting: false })).toMatchObject({ confirmLabel: "Terminate", tone: "danger", detail: expect.stringContaining("reconnect") });
    expect(lifecycleQuestion("terminate", { supportsReattach: false, filesWaiting: false }).detail).toContain("can't be resumed");
    expect(lifecycleQuestion("reconnect", { supportsReattach: true, filesWaiting: false })).toMatchObject({ confirmLabel: "Reconnect", tone: "primary" });
  });

  it("says that waiting files are left behind only where the conversation is replaced", () => {
    const left = "Files waiting in the message box are not carried over.";
    expect(lifecycleQuestion("clear", { supportsReattach: true, filesWaiting: true }).detail).toContain(left);
    expect(lifecycleQuestion("clear", { supportsReattach: true, filesWaiting: false }).detail).not.toContain(left);
    for (const action of ["terminate", "reconnect"] as const) expect(lifecycleQuestion(action, { supportsReattach: true, filesWaiting: true }).detail).not.toContain(left);
    for (const threadId of ["t1", null]) {
      const replacement = { backend: "codex", transport: "tmux", threadId };
      expect(replacementQuestion(replacement, { catalog: undefined, filesWaiting: true }).detail).toContain(left);
      expect(replacementQuestion(replacement, { catalog: undefined, filesWaiting: false }).detail).not.toContain(left);
    }
  });
});

describe("replacementQuestion", () => {
  it("names the agent and interface of a switch", () => {
    expect(replacementQuestion({ backend: "codex", transport: "tmux", threadId: null }, { catalog: claudeTtyCatalog({}), filesWaiting: false }).title).toBe("Switch to Codex, Terminal?");
  });

  it("asks to resume a picked thread", () => {
    expect(replacementQuestion({ backend: "codex", transport: "tmux", threadId: "t1" }, { catalog: undefined, filesWaiting: false })).toMatchObject({ title: "Resume this thread?", confirmLabel: "Resume" });
  });
});

describe("assistantStrip", () => {
  it("shows while the assistant is not running, with Reconnect only where it can revive", () => {
    expect(assistantStrip("idle", true)).toBeNull();
    expect(assistantStrip("running", true)).toBeNull();
    expect(assistantStrip("exited", true)).toEqual({ label: "Assistant exited", action: { id: "reconnect", label: "Reconnect" } });
    expect(assistantStrip("error", true)).toEqual({ label: "Assistant in error", action: { id: "reconnect", label: "Reconnect" } });
    expect(assistantStrip("exited", false)).toEqual({ label: "Assistant exited", action: { id: "clear", label: "Clear context" } });
  });
});

describe("isAssistantAction", () => {
  it("names the actions the assistant takes through its own calls", () => {
    expect(["clear", "terminate", "reconnect"].every(isAssistantAction)).toBe(true);
    expect(["switch", "new", "settings", "delete", "rename"].some(isAssistantAction)).toBe(false);
  });
});
