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

// A test that holds a call out passes its own host: the calls out outlive a test.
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

const CALLS = {
  reset: { request: () => vi.mocked(resetAssistant), make: (assistant: AssistantStore) => assistant.reset() },
  attach: { request: () => vi.mocked(attachAssistant), make: (assistant: AssistantStore) => assistant.attach({ backend: "codex", thread_id: "t1" }) },
  terminate: { request: () => vi.mocked(terminateAssistant), make: (assistant: AssistantStore) => assistant.terminate() },
  reattach: { request: () => vi.mocked(reattachAssistant), make: (assistant: AssistantStore) => assistant.reattach() },
};
type Call = keyof typeof CALLS;

// The next request of `call` stays out until answered.
function hold(call: Call) {
  let answer: (value: AssistantSummary) => void = () => undefined;
  CALLS[call].request().mockReturnValueOnce(new Promise<AssistantSummary>((resolve) => (answer = resolve)));
  return (id = "a1") => answer(summary(id));
}

const BUSY = "still working on your last change";

describe("lifecycle calls that overlap", () => {
  it.each<[Call, Call]>([
    ["reset", "reset"],
    ["reset", "attach"],
    ["reset", "reattach"],
    ["attach", "reset"],
    ["reattach", "reattach"],
  ])("makes no second request: a %s is out, then a %s", async (first, second) => {
    const { store: assistant } = await loaded("a1", `refused-${first}-${second}`);
    const answer = hold(first);
    const out = CALLS[first].make(assistant);
    await expect(CALLS[second].make(assistant)).rejects.toThrow(BUSY);
    expect(CALLS[second].request()).toHaveBeenCalledTimes(first === second ? 1 : 0);
    answer();
    await out;
  });

  it.each<[Call, Call]>([
    ["reset", "terminate"],
    ["attach", "terminate"],
    ["reattach", "terminate"],
    ["reattach", "reset"],
    ["reattach", "attach"],
    ["terminate", "reset"],
    ["terminate", "reattach"],
    ["terminate", "terminate"],
  ])("goes: a %s is out, then a %s", async (first, second) => {
    const { store: assistant } = await loaded("a1", `goes-${first}-${second}`);
    const answer = hold(first);
    const out = CALLS[first].make(assistant);
    CALLS[second].request().mockResolvedValueOnce(summary("a1"));
    await expect(CALLS[second].make(assistant)).resolves.toMatchObject({ session_id: "a1" });
    answer();
    await out;
  });

  it("lets a replacement go once a read names another assistant than the unanswered one started on", async () => {
    const { store: assistant } = await loaded("a1", "lost");
    hold("reset");
    void assistant.reset();
    vi.mocked(fetchMe).mockResolvedValueOnce(me(summary("a1"))).mockResolvedValueOnce(me(summary("a2")));
    await assistant.refresh();
    await expect(assistant.reset()).rejects.toThrow(BUSY);
    assistant.noteLiveSessions([row("a2")]);
    await settled();
    vi.mocked(resetAssistant).mockResolvedValueOnce(summary("a3"));
    await expect(assistant.reset()).resolves.toMatchObject({ session_id: "a3" });
  });

  it("lets a page opened again replace what an unanswered call already has", async () => {
    const { store: first } = await loaded("a1", "lost-and-left");
    hold("reset");
    void first.reset();
    const { store: second } = await loaded("a2", "lost-and-left");
    vi.mocked(resetAssistant).mockResolvedValueOnce(summary("a3"));
    await expect(second.reset()).resolves.toMatchObject({ session_id: "a3" });
  });

  it("lets a replacement go once another call's answer names another assistant", async () => {
    const { store: assistant } = await loaded("a1", "named-by-terminate");
    hold("reset");
    void assistant.reset();
    vi.mocked(terminateAssistant).mockResolvedValueOnce(summary("a2", { status: "exited" }));
    await assistant.terminate();
    vi.mocked(resetAssistant).mockResolvedValueOnce(summary("a3"));
    await expect(assistant.reset()).resolves.toMatchObject({ session_id: "a3" });
  });

  it("is not ended by a read asked for before it", async () => {
    const { store: assistant } = await loaded("a1", "old-read");
    let read: (value: MeResponse) => void = () => undefined;
    vi.mocked(fetchMe).mockReturnValueOnce(new Promise<MeResponse>((resolve) => (read = resolve)));
    const reading = assistant.refresh();
    const answer = hold("reset");
    const out = assistant.reset();
    read(me(summary("a9")));
    await reading;
    await expect(assistant.reset()).rejects.toThrow(BUSY);
    answer("a2");
    await out;
  });

  it("is not ended by the late answer of a terminate asked for before it", async () => {
    const { store: assistant } = await loaded("a1", "old-terminate");
    const terminated = hold("terminate");
    const terminating = assistant.terminate();
    vi.mocked(resetAssistant).mockResolvedValueOnce(summary("a2"));
    await assistant.reset();
    const answer = hold("reset");
    const out = assistant.reset();
    terminated("a1");
    await terminating;
    await expect(assistant.reset()).rejects.toThrow(BUSY);
    answer("a3");
    await out;
  });

  it("is not ended by an answer asked for during the replacement before it", async () => {
    const { store: assistant } = await loaded("a1", "between");
    const first = hold("reset");
    const cleared = assistant.reset();
    const terminated = hold("terminate");
    const terminating = assistant.terminate();
    first("a2");
    await cleared;
    const second = hold("reset");
    const out = assistant.reset();
    terminated("a2");
    await terminating;
    await expect(assistant.reset()).rejects.toThrow(BUSY);
    second("a3");
    await out;
  });

  it("is not released by the late answer of a replacement that was already over", async () => {
    const { store: assistant } = await loaded("a1", "overtaken");
    const first = hold("reset");
    const lost = assistant.reset();
    vi.mocked(fetchMe).mockResolvedValueOnce(me(summary("a2")));
    await assistant.refresh();
    const second = hold("reset");
    const out = assistant.reset();
    first("a2");
    await lost;
    await expect(assistant.reset()).rejects.toThrow(BUSY);
    second("a3");
    await out;
  });

  it("holds for a page opened again while the call is out", async () => {
    const { store: first } = await loaded("a1", "two-pages");
    const { store: second } = await loaded("a1", "two-pages");
    let answer: (value: AssistantSummary) => void = () => undefined;
    vi.mocked(resetAssistant)
      .mockReturnValueOnce(new Promise<AssistantSummary>((resolve) => (answer = resolve)))
      .mockResolvedValueOnce(summary("a3"));
    const call = first.reset();
    await expect(second.reset()).rejects.toThrow(BUSY);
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

  it.each<Call>(["reset", "reattach"])("lets the next %s go after a failed one", async (call) => {
    const { store: assistant } = await loaded();
    CALLS[call].request().mockRejectedValueOnce(new Error("launch failed")).mockResolvedValueOnce(summary("a2"));
    await expect(CALLS[call].make(assistant)).rejects.toThrow("launch failed");
    await expect(CALLS[call].make(assistant)).resolves.toMatchObject({ session_id: "a2" });
  });
});

describe("a store whose page is gone", () => {
  it("reports no late auth failure", async () => {
    const { store: assistant, onAuthFailure } = await loaded("a1", "gone-auth");
    const close = assistant.connect();
    const fail: ((error: Error) => void)[] = [];
    const rejects = () => new Promise<never>((_, reject) => fail.push(reject));
    vi.mocked(fetchMe).mockImplementationOnce(rejects);
    vi.mocked(resetAssistant).mockImplementationOnce(rejects);
    vi.mocked(fetchBackendThreads).mockImplementationOnce(rejects);
    const reading = assistant.refresh();
    const resetting = assistant.reset();
    const listing = assistant.listThreads("codex", null);
    close();
    fail.forEach((reject) => reject(authError()));
    await reading;
    await expect(resetting).resolves.toBeNull();
    await expect(listing).rejects.toThrow("signed out");
    expect(onAuthFailure).not.toHaveBeenCalled();
  });

  it("sets nothing from a late answer", async () => {
    const { store: assistant } = await loaded("a1", "gone-answer");
    const close = assistant.connect();
    let read: (value: MeResponse) => void = () => undefined;
    vi.mocked(fetchMe).mockReturnValueOnce(new Promise<MeResponse>((resolve) => (read = resolve)));
    const answer = hold("reset");
    const reading = assistant.refresh();
    const resetting = assistant.reset();
    const seen = vi.fn();
    assistant.subscribe(seen);
    close();
    read(me(summary("a2")));
    answer("a2");
    await reading;
    await resetting;
    expect(seen).not.toHaveBeenCalled();
    expect(assistant.getState().assistant?.session_id).toBe("a1");
  });

  it("is heard again once connected again, as on a double mount", async () => {
    const { store: assistant } = store();
    assistant.connect()();
    assistant.connect();
    vi.mocked(fetchMe).mockResolvedValueOnce(me(summary("a1")));
    await assistant.load();
    expect(assistant.getState().load).toBe("ready");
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
