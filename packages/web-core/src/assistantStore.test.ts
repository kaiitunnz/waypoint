import { beforeEach, describe, expect, it, vi } from "vitest";

import { AuthError, attachAssistant, fetchBackendThreads, fetchMe, reattachAssistant, resetAssistant, terminateAssistant } from "./api";
import { AssistantStore } from "./assistantStore";
import type { AssistantSummary, MeResponse, SessionRecord } from "./types";

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  fetchMe: vi.fn(),
  resetAssistant: vi.fn(),
  attachAssistant: vi.fn(),
  terminateAssistant: vi.fn(),
  reattachAssistant: vi.fn(),
  fetchBackendThreads: vi.fn(),
}));

const summary = (session_id: string, patch: Partial<AssistantSummary> = {}): AssistantSummary =>
  ({ session_id, backend: "claude_code", transport: "claude_tty", status: "idle", supports_reattach: true, ...patch }) as AssistantSummary;
const me = (assistant: AssistantSummary | null): MeResponse => ({ assistant, backends: [] }) as unknown as MeResponse;
const row = (id: string, source: SessionRecord["source"] = "assistant") => ({ id, source });
const authError = () => new AuthError("signed out");

const settled = () => new Promise((done) => setTimeout(done, 0));

// A test that holds a call out passes its own host: the store's busy hosts outlive a test.
function store(onAuthFailure = vi.fn(), host = "h") {
  return { store: new AssistantStore(host, "t", onAuthFailure), onAuthFailure };
}

async function loaded(id = "a1", host = "h") {
  vi.mocked(fetchMe).mockResolvedValueOnce(me(summary(id)));
  const made = store(vi.fn(), host);
  await made.store.load();
  return made;
}

beforeEach(() => {
  vi.resetAllMocks();
});

describe("loading", () => {
  it("is ready with the assistant and the backends", async () => {
    const { store: assistant } = await loaded();
    expect(assistant.getState()).toEqual({ load: "ready", assistant: summary("a1"), backends: [] });
  });

  it("is disabled where the server has none", async () => {
    vi.mocked(fetchMe).mockResolvedValueOnce(me(null));
    const { store: assistant } = store();
    await assistant.load();
    expect(assistant.getState().load).toBe("disabled");
  });

  it("fails, and a retry loads again", async () => {
    vi.mocked(fetchMe).mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce(me(summary("a1")));
    const { store: assistant, onAuthFailure } = store();
    const seen: string[] = [];
    assistant.subscribe(() => seen.push(assistant.getState().load));
    await assistant.load();
    expect(assistant.getState().load).toBe("error");
    await assistant.load();
    expect(seen).toEqual(["loading", "error", "loading", "ready"]);
    expect(onAuthFailure).not.toHaveBeenCalled();
  });

  it("reports an auth failure and shows no error", async () => {
    vi.mocked(fetchMe).mockRejectedValueOnce(authError());
    const { store: assistant, onAuthFailure } = store();
    await assistant.load();
    expect(onAuthFailure).toHaveBeenCalledOnce();
    expect(assistant.getState().load).toBe("loading");
  });

  it("keeps what it shows when a quiet read fails", async () => {
    const { store: assistant } = await loaded();
    vi.mocked(fetchMe).mockRejectedValueOnce(new Error("down"));
    await assistant.refresh();
    expect(assistant.getState()).toMatchObject({ load: "ready", assistant: { session_id: "a1" } });
  });

  it("takes the latest of two reads", async () => {
    let first: (value: MeResponse) => void = () => undefined;
    vi.mocked(fetchMe)
      .mockReturnValueOnce(new Promise<MeResponse>((resolve) => (first = resolve)))
      .mockResolvedValueOnce(me(summary("new")));
    const { store: assistant } = store();
    const slow = assistant.load();
    await assistant.refresh();
    first(me(summary("old")));
    await slow;
    expect(assistant.getState().assistant?.session_id).toBe("new");
  });
});

describe("lifecycle calls", () => {
  it.each([
    ["reset", () => vi.mocked(resetAssistant), (assistant: AssistantStore) => assistant.reset({ backend: "codex" }), ["h", "t", { backend: "codex" }]],
    ["attach", () => vi.mocked(attachAssistant), (assistant: AssistantStore) => assistant.attach({ backend: "codex", thread_id: "t1" }), ["h", "t", { backend: "codex", thread_id: "t1" }]],
    ["terminate", () => vi.mocked(terminateAssistant), (assistant: AssistantStore) => assistant.terminate(), ["h", "t"]],
    ["reattach", () => vi.mocked(reattachAssistant), (assistant: AssistantStore) => assistant.reattach(), ["h", "t"]],
  ] as const)("%s adopts the summary it returns", async (_, mocked, call, args) => {
    const { store: assistant } = await loaded();
    mocked().mockResolvedValueOnce(summary("a2"));
    await expect(call(assistant)).resolves.toMatchObject({ session_id: "a2" });
    expect(mocked()).toHaveBeenCalledWith(...args);
    expect(assistant.getState()).toMatchObject({ load: "ready", assistant: { session_id: "a2" } });
  });

  it("throws a failed call and keeps the assistant", async () => {
    const { store: assistant } = await loaded();
    vi.mocked(resetAssistant).mockRejectedValueOnce(new Error("launch failed"));
    await expect(assistant.reset()).rejects.toThrow("launch failed");
    expect(assistant.getState().assistant?.session_id).toBe("a1");
  });

  it("answers null on an auth failure", async () => {
    const { store: assistant, onAuthFailure } = await loaded();
    vi.mocked(terminateAssistant).mockRejectedValueOnce(authError());
    await expect(assistant.terminate()).resolves.toBeNull();
    expect(onAuthFailure).toHaveBeenCalledOnce();
  });

  it("is not undone by a read that began before it", async () => {
    const { store: assistant } = await loaded();
    let answer: (value: MeResponse) => void = () => undefined;
    vi.mocked(fetchMe).mockReturnValueOnce(new Promise<MeResponse>((resolve) => (answer = resolve)));
    vi.mocked(resetAssistant).mockResolvedValueOnce(summary("a2"));
    const reading = assistant.refresh();
    await assistant.reset();
    answer(me(summary("a1")));
    await reading;
    expect(assistant.getState().assistant?.session_id).toBe("a2");
  });
});

describe("one lifecycle call at a time", () => {
  it.each([
    ["reset", (assistant: AssistantStore) => assistant.reset()],
    ["attach", (assistant: AssistantStore) => assistant.attach({ backend: "codex", thread_id: "t1" })],
    ["terminate", (assistant: AssistantStore) => assistant.terminate()],
    ["reattach", (assistant: AssistantStore) => assistant.reattach()],
  ] as const)("makes no request for a %s while a reset is out", async (name, second) => {
    const { store: assistant } = await loaded("a1", `held-${name}`);
    let answer: (value: AssistantSummary) => void = () => undefined;
    vi.mocked(resetAssistant).mockReturnValueOnce(new Promise<AssistantSummary>((resolve) => (answer = resolve)));
    const first = assistant.reset();
    await expect(second(assistant)).rejects.toThrow("still working on your last change");
    expect(resetAssistant).toHaveBeenCalledTimes(1);
    for (const call of [attachAssistant, terminateAssistant, reattachAssistant]) expect(call).not.toHaveBeenCalled();
    answer(summary("a2"));
    await expect(first).resolves.toMatchObject({ session_id: "a2" });
  });

  it("holds for a page opened again while the call is out", async () => {
    const { store: first } = await loaded("a1", "two-pages");
    const { store: second } = await loaded("a1", "two-pages");
    let answer: (value: AssistantSummary) => void = () => undefined;
    vi.mocked(resetAssistant)
      .mockReturnValueOnce(new Promise<AssistantSummary>((resolve) => (answer = resolve)))
      .mockResolvedValueOnce(summary("a3"));
    const call = first.reset();
    await expect(second.reset()).rejects.toThrow("still working on your last change");
    expect(resetAssistant).toHaveBeenCalledTimes(1);
    answer(summary("a2"));
    await call;
    await expect(second.reset()).resolves.toMatchObject({ session_id: "a3" });
  });

  it("lets the next call go after one that went", async () => {
    const { store: assistant } = await loaded();
    vi.mocked(resetAssistant).mockResolvedValueOnce(summary("a2"));
    vi.mocked(terminateAssistant).mockResolvedValueOnce(summary("a2", { status: "exited" }));
    await assistant.reset();
    await expect(assistant.terminate()).resolves.toMatchObject({ status: "exited" });
    expect(terminateAssistant).toHaveBeenCalledTimes(1);
  });

  it("lets the next call go after a failed one", async () => {
    const { store: assistant } = await loaded();
    vi.mocked(resetAssistant).mockRejectedValueOnce(new Error("launch failed")).mockResolvedValueOnce(summary("a2"));
    await expect(assistant.reset()).rejects.toThrow("launch failed");
    await expect(assistant.reset()).resolves.toMatchObject({ session_id: "a2" });
  });
});

describe("a late lifecycle answer", () => {
  it("does not leave the page on the conversation the list has moved from", async () => {
    const { store: assistant } = await loaded("a1", "late");
    let answer: (value: AssistantSummary) => void = () => undefined;
    let read: (value: MeResponse) => void = () => undefined;
    vi.mocked(terminateAssistant).mockReturnValueOnce(new Promise<AssistantSummary>((resolve) => (answer = resolve)));
    vi.mocked(fetchMe)
      .mockReturnValueOnce(new Promise<MeResponse>((resolve) => (read = resolve)))
      .mockResolvedValueOnce(me(summary("a2")));
    const terminating = assistant.terminate();
    // Another device replaced the assistant: the list names it and the read goes out.
    assistant.noteLiveSessions([row("a2")]);
    answer(summary("a1", { status: "exited" }));
    await terminating;
    read(me(summary("a2")));
    await settled();
    expect(assistant.getState().assistant?.session_id).toBe("a1");
    assistant.noteLiveSessions([row("a2")]);
    await settled();
    expect(assistant.getState().assistant?.session_id).toBe("a2");
  });
});

describe("the live session list", () => {
  it("is ignored while the first read is out", () => {
    const { store: assistant } = store();
    assistant.noteLiveSessions([row("a1")]);
    expect(fetchMe).not.toHaveBeenCalled();
  });

  it("leaves the assistant alone while the list agrees", async () => {
    const { store: assistant } = await loaded();
    assistant.noteLiveSessions([row("a1"), row("s1", "managed")]);
    expect(fetchMe).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["names another one", [row("a2")]],
    ["shows the old one beside the new", [row("a1"), row("a2")]],
    ["no longer names it", [row("a1", "managed")]],
  ])("is followed when it %s", async (_, rows) => {
    const { store: assistant } = await loaded();
    vi.mocked(fetchMe).mockResolvedValueOnce(me(summary("a2")));
    assistant.noteLiveSessions(rows);
    await vi.waitFor(() => expect(assistant.getState().assistant?.session_id).toBe("a2"));
  });

  it("reads once for one disagreement", async () => {
    const { store: assistant } = await loaded();
    vi.mocked(fetchMe).mockResolvedValue(me(summary("a1")));
    assistant.noteLiveSessions([row("a1"), row("a2")]);
    await vi.waitFor(() => expect(fetchMe).toHaveBeenCalledTimes(2));
    assistant.noteLiveSessions([row("a1"), row("a2")]);
    await Promise.resolve();
    expect(fetchMe).toHaveBeenCalledTimes(2);
  });

  it("finds an assistant that appears where there was none", async () => {
    vi.mocked(fetchMe).mockResolvedValueOnce(me(null));
    const { store: assistant } = store();
    await assistant.load();
    vi.mocked(fetchMe).mockResolvedValueOnce(me(summary("a1")));
    assistant.noteLiveSessions([row("a1")]);
    await vi.waitFor(() => expect(assistant.getState().load).toBe("ready"));
  });
});

describe("listThreads", () => {
  it("normalises each thread and reports an auth failure", async () => {
    const { store: assistant, onAuthFailure } = store();
    vi.mocked(fetchBackendThreads).mockResolvedValueOnce([{ id: "t1", title: null, updated_at: 1_700_000_000, preview: "hi" }]);
    await expect(assistant.listThreads("codex", "work")).resolves.toEqual([{ id: "t1", title: "t1", updatedAt: "2023-11-14T22:13:20.000Z", preview: "hi" }]);
    expect(fetchBackendThreads).toHaveBeenCalledWith("h", "t", "codex", { accountProfileId: "work" });
    vi.mocked(fetchBackendThreads).mockRejectedValueOnce(authError());
    await expect(assistant.listThreads("codex", null)).rejects.toThrow("signed out");
    expect(onAuthFailure).toHaveBeenCalledOnce();
  });
});

describe("a follow-up read that fails", () => {
  it("is tried again by the next list that says the same", async () => {
    const { store: assistant } = await loaded("a1");
    vi.mocked(fetchMe).mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce(me(summary("a2")));
    assistant.noteLiveSessions([row("a2")]);
    await settled();
    expect(assistant.getState()).toMatchObject({ load: "ready", assistant: summary("a1") });
    assistant.noteLiveSessions([row("a2")]);
    await settled();
    expect(assistant.getState().assistant).toEqual(summary("a2"));
    expect(fetchMe).toHaveBeenCalledTimes(3);
  });
});
