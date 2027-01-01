import type { BackendCatalog } from "../backends";
import type { EventRecord, EventsPage, HeldMessage, PendingQuestionsSnapshot, SessionRecord } from "../types";
import { mergePendingQuestionSnapshot } from "./askQuestion";
import type { ConnectionState } from "./connection";
import type { ModelNotice } from "./modelNotice";
import { applySideQuestionFrame, EMPTY_SIDE_QUESTIONS, type SideQuestionFrame, type SideQuestionState } from "./sideQuestions";
import { carriedBackgroundAfter, INITIAL_TRIM_STATE, loadedTrimState, olderTrimState, trimStream, type TrimState } from "./streamTrim";
import { foldOlderEvents, mergeEvents, minRawSequence, sanitizeEvent } from "./transcript";

export interface StreamState extends TrimState {
  session: SessionRecord | null;
  // Coalesced: streamed deltas of one item are one event.
  events: EventRecord[];
  hasOlder: boolean;
  // The lowest raw sequence loaded, where the next older page starts.
  oldestSequence: number | null;
  // Whether the tail page has loaded; the session record alone can arrive first, over the socket.
  loaded: boolean;
  // The newest task snapshot as of the tail page or the last trim, which may predate the loaded events.
  latestTodo: EventRecord | null;
  loadingOlder: boolean;
  pendingQuestions: PendingQuestionsSnapshot | null;
  heldMessages: HeldMessage[];
  sideQuestions: SideQuestionState;
  // Bumped when a live side question first arrives, which opens its panel.
  sideQuestionArrivals: number;
  // From a live model.change only; cleared when the session's resolved model clears.
  modelNotice: ModelNotice | null;
  // The latest `/copy` result for the clipboard; `seq` tells a repeat from a standing one.
  clipboard: { text: string; seq: number } | null;
  connection: ConnectionState;
  // How many times the socket has opened; a picture that could not load is tried again when this moves.
  socketOpens: number;
  error: string | null;
  // The HTTP status behind `error`, when it came from one.
  errorStatus: number | null;
  // How many errors have been reported, so a repeated message can be told from a standing one.
  errorCount: number;
}

export const INITIAL_STREAM_STATE: StreamState = {
  session: null,
  events: [],
  hasOlder: false,
  oldestSequence: null,
  loaded: false,
  latestTodo: null,
  ...INITIAL_TRIM_STATE,
  loadingOlder: false,
  pendingQuestions: null,
  heldMessages: [],
  sideQuestions: EMPTY_SIDE_QUESTIONS,
  sideQuestionArrivals: 0,
  modelNotice: null,
  clipboard: null,
  connection: "connecting",
  socketOpens: 0,
  error: null,
  errorStatus: null,
  errorCount: 0,
};

export type StreamAction =
  | { type: "reset" }
  | { type: "loaded"; session: SessionRecord; page: EventsPage }
  // A live batch, already sanitized.
  | { type: "events"; events: EventRecord[] }
  | { type: "olderRequested" }
  // `before` is the cursor the page was asked for.
  | { type: "older"; page: EventsPage; before: number }
  | { type: "olderFailed" }
  | { type: "following"; following: boolean }
  | { type: "trimLimit"; limit: number | null }
  | { type: "hiddenLong"; hiddenLong: boolean }
  | { type: "catalog"; catalog: BackendCatalog }
  | { type: "session"; session: SessionRecord }
  // `replace` for a socket's first frame, which restarts the server's revision counter.
  | { type: "pendingQuestions"; snapshot: PendingQuestionsSnapshot; replace: boolean }
  | { type: "heldMessages"; messages: HeldMessage[] }
  | { type: "sideQuestion"; frame: SideQuestionFrame }
  | { type: "modelNotice"; notice: ModelNotice }
  | { type: "clipboard"; text: string }
  | { type: "connection"; connection: ConnectionState }
  | { type: "error"; message: string | null; status?: number };

// The highest event id in `events` or `from`, whichever is greater: where a reconnect resumes.
export function maxEventId(events: readonly EventRecord[], from: number | null = null): number | null {
  return events.reduce<number | null>(
    (highest, event) => (event.id === undefined || (highest !== null && highest >= event.id) ? highest : event.id),
    from,
  );
}

export function maxSequence(events: readonly EventRecord[]): number | null {
  return events.reduce<number | null>((highest, event) => (highest !== null && highest >= event.sequence ? highest : event.sequence), null);
}

// The events a client has not applied yet, given the highest event id it has: an
// event carries its id, and a coalesced item keeps its first, so only ids tell
// a repeated delta from a new one.
export function takeNewer(events: readonly EventRecord[], latestId: number | null): EventRecord[] {
  return latestId === null ? [...events] : events.filter((event) => event.id === undefined || event.id > latestId);
}

function coalesce(events: EventRecord[], into: EventRecord[] = []): EventRecord[] {
  return events.reduce<EventRecord[]>((acc, event) => mergeEvents(acc, event), into);
}

// The trim is part of the step that calls for it. Dispatched afterwards by an effect on the
// events, it never settles: React replays it over a batch still pending, each time as new
// events.
export function streamReducer(state: StreamState, action: StreamAction): StreamState {
  const next = apply(state, action);
  return next === state ? state : trimStream(next);
}

function apply(state: StreamState, action: StreamAction): StreamState {
  switch (action.type) {
    case "reset":
      return { ...INITIAL_STREAM_STATE, trimLimit: state.trimLimit, hiddenLong: state.hiddenLong, catalog: state.catalog };
    case "loaded": {
      const sanitized = action.page.events.map(sanitizeEvent);
      return {
        ...state,
        // A frame the socket delivered first is newer than this snapshot.
        session: state.session ?? action.session,
        events: coalesce(sanitized),
        hasOlder: action.page.has_more,
        oldestSequence: minRawSequence(sanitized),
        loaded: true,
        latestTodo: action.page.latest_todo ? sanitizeEvent(action.page.latest_todo) : null,
        ...loadedTrimState(action.page),
        pendingQuestions: action.page.pending_questions
          ? mergePendingQuestionSnapshot(state.pendingQuestions, action.page.pending_questions, false)
          : state.pendingQuestions,
        error: null,
        errorStatus: null,
      };
    }
    case "events": {
      const events = coalesce(action.events, state.events);
      return { ...state, events, carriedBackground: carriedBackgroundAfter(state, events, action.events) };
    }
    case "olderRequested":
      return { ...state, historyHeld: true, loadingOlder: true };
    case "olderFailed":
      return { ...state, loadingOlder: false };
    case "following": {
      const historyHeld = action.following ? false : state.historyHeld;
      if (action.following === state.following && historyHeld === state.historyHeld) return state;
      return { ...state, following: action.following, historyHeld };
    }
    case "trimLimit":
      return action.limit === state.trimLimit ? state : { ...state, trimLimit: action.limit };
    case "hiddenLong":
      return action.hiddenLong === state.hiddenLong ? state : { ...state, hiddenLong: action.hiddenLong };
    case "catalog":
      return action.catalog === state.catalog ? state : { ...state, catalog: action.catalog };
    case "older": {
      // A live batch still pending when the page was asked for replays ahead of the request,
      // and its trim leaves a gap between the page and the loaded events.
      if (action.before !== state.oldestSequence) return { ...state, loadingOlder: false };
      if (action.page.events.length === 0) return { ...state, hasOlder: false, loadingOlder: false };
      const sanitized = action.page.events.map(sanitizeEvent);
      return {
        ...state,
        ...olderTrimState(state, foldOlderEvents(state.events, sanitized)),
        loadingOlder: false,
        hasOlder: action.page.has_more,
        oldestSequence: Math.min(action.before, minRawSequence(sanitized)!),
      };
    }
    case "session":
      return {
        ...state,
        session: action.session,
        modelNotice: action.session.resolved_model ? state.modelNotice : null,
      };
    case "heldMessages":
      return { ...state, heldMessages: action.messages };
    case "sideQuestion": {
      const { state: sideQuestions, expand } = applySideQuestionFrame(state.sideQuestions, action.frame);
      if (sideQuestions === state.sideQuestions) return state;
      return {
        ...state,
        sideQuestions,
        sideQuestionArrivals: state.sideQuestionArrivals + (expand ? 1 : 0),
      };
    }
    case "modelNotice":
      return { ...state, modelNotice: action.notice };
    case "clipboard":
      return { ...state, clipboard: { text: action.text, seq: (state.clipboard?.seq ?? 0) + 1 } };
    case "pendingQuestions":
      return {
        ...state,
        pendingQuestions: mergePendingQuestionSnapshot(state.pendingQuestions, action.snapshot, action.replace),
      };
    case "connection":
      return { ...state, connection: action.connection, socketOpens: state.socketOpens + (action.connection === "open" ? 1 : 0) };
    case "error":
      return {
        ...state,
        error: action.message,
        errorStatus: action.message === null ? null : (action.status ?? null),
        errorCount: action.message === null ? state.errorCount : state.errorCount + 1,
      };
  }
}
