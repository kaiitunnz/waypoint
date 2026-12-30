// Clear, switch and attach change the assistant's session id, from this window or another.
import { assistantMoved, assistantRowIds, assistantThreadOption, type AssistantThreadCalls, type BackendThreadSummary } from "./assistant";
import { attachAssistant, fetchBackendThreads, fetchMe, isAuthError, reattachAssistant, resetAssistant, terminateAssistant } from "./api";
import type { AssistantAttachRequest, AssistantResetRequest, AssistantSummary, AssistantThreadOption, Backend, BackendDescriptor, SessionRecord } from "./types";

export type AssistantLoad = "loading" | "ready" | "disabled" | "error";

export interface AssistantState {
  load: AssistantLoad;
  assistant: AssistantSummary | null;
  backends: BackendDescriptor[];
}

const INITIAL: AssistantState = { load: "loading", assistant: null, backends: [] };

const ASSISTANT_BUSY = "The assistant is still working on your last change.";

// The hosts with a lifecycle call out. It outlives a store, since a page left and opened again makes a new
// one while the call is still out. The server does not order two, and a second reset leaves a second assistant.
const busyHosts = new Set<string>();

export class AssistantStore implements AssistantThreadCalls {
  private state: AssistantState = INITIAL;
  private listeners = new Set<() => void>();
  // The latest read wins.
  private reads = 0;
  // Bumped by each lifecycle answer: a read begun before it is out of date.
  private adoptions = 0;
  // The last disagreement between the list and the summary that was followed up.
  private followed = "";

  constructor(
    private readonly host: string,
    private readonly token: string,
    private readonly onAuthFailure: () => void,
  ) {}

  getState = (): AssistantState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  private set(next: AssistantState) {
    this.state = next;
    this.listeners.forEach((listener) => listener());
  }

  // Shows the loading state; a failure shows the error state.
  load = (): Promise<void> => this.read(false);

  // Keeps what is shown until an answer arrives; a failure changes nothing.
  refresh = (): Promise<void> => this.read(true);

  private async read(quiet: boolean): Promise<void> {
    const reading = ++this.reads;
    const adopted = this.adoptions;
    if (!quiet) this.set({ ...this.state, load: "loading" });
    const stale = () => reading !== this.reads || adopted !== this.adoptions;
    try {
      const me = await fetchMe(this.host, this.token);
      if (stale()) return;
      const assistant = me.assistant ?? null;
      this.set({ load: assistant ? "ready" : "disabled", assistant, backends: me.backends ?? [] });
    } catch (error) {
      if (stale()) return;
      if (isAuthError(error)) {
        this.onAuthFailure();
        return;
      }
      if (!quiet) this.set({ ...this.state, load: "error" });
      // What the list disagreed with is still unread, so the next list asks again.
      else this.followed = "";
    }
  }

  noteLiveSessions = (sessions: readonly Pick<SessionRecord, "id" | "source">[] | null): void => {
    if (sessions === null || this.state.load === "loading") return;
    const rows = assistantRowIds(sessions);
    const current = this.state.assistant?.session_id ?? null;
    const seen = `${current}|${rows.join(",")}`;
    if (seen === this.followed) return;
    this.followed = seen;
    if (assistantMoved(current, rows)) void this.refresh();
  };

  // Adopts the summary a lifecycle call returns. An auth failure answers null; any other is thrown, as is a
  // call made while one is out.
  private async act(run: () => Promise<AssistantSummary>): Promise<AssistantSummary | null> {
    if (busyHosts.has(this.host)) throw new Error(ASSISTANT_BUSY);
    busyHosts.add(this.host);
    try {
      const assistant = await run();
      this.adoptions += 1;
      // The answer drops any read still out, so the next list is followed up afresh.
      this.followed = "";
      this.set({ ...this.state, load: "ready", assistant });
      return assistant;
    } catch (error) {
      if (isAuthError(error)) {
        this.onAuthFailure();
        return null;
      }
      throw error;
    } finally {
      busyHosts.delete(this.host);
    }
  }

  reset = (request: AssistantResetRequest = {}) => this.act(() => resetAssistant(this.host, this.token, request));
  attach = (request: AssistantAttachRequest) => this.act(() => attachAssistant(this.host, this.token, request));
  terminate = () => this.act(() => terminateAssistant(this.host, this.token));
  reattach = () => this.act(() => reattachAssistant(this.host, this.token));

  listThreads = async (backend: Backend, accountProfileId: string | null): Promise<AssistantThreadOption[]> => {
    try {
      const threads = await fetchBackendThreads<BackendThreadSummary>(this.host, this.token, backend, { accountProfileId });
      return threads.map(assistantThreadOption);
    } catch (error) {
      if (isAuthError(error)) this.onAuthFailure();
      throw error;
    }
  };
}
