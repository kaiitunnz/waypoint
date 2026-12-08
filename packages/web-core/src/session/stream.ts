import { currentTodoEvent } from "../todos";
import type { EventRecord, EventsPage, HeldMessage, PendingQuestionsSnapshot, SessionRecord } from "../types";
import { mergePendingQuestionSnapshot } from "./askQuestion";
import { carriedTaskEvents } from "./backgroundTasks";
import type { ConnectionState } from "./connection";
import type { ModelNotice } from "./modelNotice";
import { applySideQuestionFrame, EMPTY_SIDE_QUESTIONS, type SideQuestionFrame, type SideQuestionState } from "./sideQuestions";
import { taskEntries } from "./taskCalls";
import { foldOlderEvents, mergeEvents, minRawSequence, sanitizeEvent } from "./transcript";
import { passedTaskCards, restoreTaskCards, trimTranscript, windowMessages } from "./trim";

export interface StreamState {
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
  // What a trim dropped from `events` of the background tasks still running: their
  // launches and newest progress reports.
  carriedTasks: EventRecord[];
  // Task cards a trim dropped while they took later updates, until paging loads them again.
  carriedCards: EventRecord[];
  // The messages a trim keeps: as many as a fresh open shows.
  pageMessages: number;
  // The view is at the transcript's end and follows it.
  following: boolean;
  // Older messages were asked for, and the view has not been back to the end since.
  historyHeld: boolean;
  loadingOlder: boolean;
  // A trim left the loaded events starting where a turn does.
  headAtTurn: boolean;
  // The events a transcript may hold before it is trimmed; null while trimming is off.
  trimLimit: number | null;
  // The tab has been hidden long enough for a place being read to be given up.
  hiddenLong: boolean;
  // A trim that left more than its limit tries again only once the events number `length`.
  trimWait: { limit: number; length: number } | null;
  // Counts the trims that took away a place being read, which the view answers by going to the end.
  jumps: number;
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
  carriedTasks: [],
  carriedCards: [],
  pageMessages: 0,
  following: true,
  historyHeld: false,
  loadingOlder: false,
  headAtTurn: false,
  trimLimit: null,
  hiddenLong: false,
  trimWait: null,
  jumps: 0,
  pendingQuestions: null,
  heldMessages: [],
  sideQuestions: EMPTY_SIDE_QUESTIONS,
  sideQuestionArrivals: 0,
  modelNotice: null,
  clipboard: null,
  connection: "connecting",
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
  | { type: "trimPolicy"; limit: number | null; hiddenLong: boolean }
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

// The events a client has not applied yet, given the highest event id it has: an
// event carries its id, and a coalesced item keeps its first, so only ids tell
// a repeated delta from a new one.
export function takeNewer(events: readonly EventRecord[], latestId: number | null): EventRecord[] {
  return latestId === null ? [...events] : events.filter((event) => event.id === undefined || event.id > latestId);
}

export function coalesce(events: EventRecord[], into: EventRecord[] = []): EventRecord[] {
  return events.reduce<EventRecord[]>((acc, event) => mergeEvents(acc, event), into);
}

// The least a transcript that could not get under its limit grows before another try.
const TRIM_RETRY_EVENTS = 100;

function trim(state: StreamState): StreamState {
  const { trimLimit: limit, hiddenLong } = state;
  // A page on its way was asked for ahead of the first loaded event.
  if (limit === null || state.events.length <= limit || state.loadingOlder) return state;
  const reading = !state.following || state.historyHeld;
  if (reading && !hiddenLong) return state;
  const wait = state.trimWait;
  if (wait && wait.limit === limit && state.events.length < wait.length) return state;
  const cut = trimTranscript(state.events, {
    messages: state.pageMessages,
    limit,
    pendingQuestions: state.pendingQuestions,
    planMode: state.session?.permission_mode === "plan",
  });
  const length = cut ? cut.events.length : state.events.length;
  const trimWait = length > limit ? { limit, length: length + Math.max(TRIM_RETRY_EVENTS, limit / 10) } : null;
  if (!cut) return { ...state, trimWait };
  const dropped = state.events.slice(0, state.events.length - cut.events.length);
  return {
    ...state,
    events: cut.events,
    hasOlder: true,
    oldestSequence: cut.oldestSequence,
    headAtTurn: cut.headAtTurn,
    latestTodo: currentTodoEvent(state.events, state.latestTodo),
    carriedTasks: carriedTaskEvents([...state.carriedTasks, ...dropped], cut.events),
    carriedCards: passedTaskCards(state.carriedCards, dropped, cut.oldestSequence),
    trimWait,
    ...(reading ? { following: true, historyHeld: false, jumps: state.jumps + 1 } : null),
  };
}

// The changes after which a transcript may be due a trim.
const TRIMS_AFTER: ReadonlySet<StreamAction["type"]> = new Set(["loaded", "events", "older", "olderFailed", "following", "trimPolicy"]);

// A trim is part of the change that calls for it. Dispatched afterwards by an effect on
// the events, it never settles: React replays it over a batch still pending, each time as
// new events.
export function streamReducer(state: StreamState, action: StreamAction): StreamState {
  const next = apply(state, action);
  return next === state || !TRIMS_AFTER.has(action.type) ? next : trim(next);
}

function apply(state: StreamState, action: StreamAction): StreamState {
  switch (action.type) {
    case "reset":
      return { ...INITIAL_STREAM_STATE, trimLimit: state.trimLimit, hiddenLong: state.hiddenLong };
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
        carriedTasks: [],
        carriedCards: [],
        pageMessages: windowMessages(action.page),
        headAtTurn: false,
        trimWait: null,
        pendingQuestions: action.page.pending_questions
          ? mergePendingQuestionSnapshot(state.pendingQuestions, action.page.pending_questions, false)
          : state.pendingQuestions,
        error: null,
        errorStatus: null,
      };
    }
    case "events": {
      const events = coalesce(action.events, state.events);
      // A report or a stop call can end a carried task, or replace its progress.
      const changed = state.carriedTasks.length > 0 && taskEntries(action.events).length > 0;
      return { ...state, events, carriedTasks: changed ? carriedTaskEvents(state.carriedTasks, events) : state.carriedTasks };
    }
    case "olderRequested":
      return { ...state, historyHeld: true, loadingOlder: true };
    case "olderFailed":
      return { ...state, loadingOlder: false };
    case "following":
      if (action.following === state.following) return state;
      return { ...state, following: action.following, historyHeld: action.following ? false : state.historyHeld };
    case "trimPolicy":
      if (action.limit === state.trimLimit && action.hiddenLong === state.hiddenLong) return state;
      return { ...state, trimLimit: action.limit, hiddenLong: action.hiddenLong };
    case "older": {
      // A trim that ran after the page was asked for leaves a gap ahead of it.
      if (action.before !== state.oldestSequence) return { ...state, loadingOlder: false };
      if (action.page.events.length === 0) return { ...state, hasOlder: false, loadingOlder: false };
      const sanitized = action.page.events.map(sanitizeEvent);
      const incomingMin = minRawSequence(sanitized);
      const { events, held } = restoreTaskCards(foldOlderEvents(state.events, sanitized), state.carriedCards);
      return {
        ...state,
        events,
        carriedCards: held,
        carriedTasks: state.carriedTasks.length > 0 ? carriedTaskEvents(state.carriedTasks, events) : state.carriedTasks,
        loadingOlder: false,
        headAtTurn: false,
        trimWait: null,
        hasOlder: action.page.has_more,
        oldestSequence:
          incomingMin === null
            ? state.oldestSequence
            : state.oldestSequence === null
              ? incomingMin
              : Math.min(state.oldestSequence, incomingMin),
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
      return { ...state, connection: action.connection };
    case "error":
      return {
        ...state,
        error: action.message,
        errorStatus: action.message === null ? null : (action.status ?? null),
        errorCount: action.message === null ? state.errorCount : state.errorCount + 1,
      };
  }
}
