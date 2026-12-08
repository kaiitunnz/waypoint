// When a stream's transcript is trimmed, and what it carries of what a trim dropped.

import type { BackendCatalog } from "../backends";
import { currentTodoEvent } from "../todos";
import type { EventRecord, EventsPage } from "../types";
import { carriedBackgroundEvents } from "./backgroundTasks";
import type { StreamState } from "./stream";
import { taskEntries } from "./taskCalls";
import { messagesToKeep, passedTodoCards, restoreTodoCards, trimTranscript } from "./trim";

export interface TrimState {
  // The events a transcript may hold before it is trimmed; null while trimming is off.
  trimLimit: number | null;
  // The tab has stayed hidden long enough to give up a place being read.
  hiddenLong: boolean;
  // The backends as the server describes them, which decide what the screen offers a decision on.
  catalog: BackendCatalog | undefined;
  // The view follows the transcript's end.
  following: boolean;
  // Older messages were asked for, and the view has not been back to the end since.
  historyHeld: boolean;
  // The messages a fresh open shows, which a trim keeps.
  keptMessages: number;
  // A trim that left more than its limit tries again only once the events number `length`.
  trimWait: { limit: number; length: number } | null;
  // Counts the trims of a place being read; the view answers each by going to the end.
  jumps: number;
  // A trim left the first loaded event starting a turn.
  headAtTurn: boolean;
  // Events of running background tasks that a trim took out of `events`: their launches and
  // newest progress reports.
  carriedBackground: EventRecord[];
  // Dropped todo cards whose newest state paging back does not return, until they load again.
  carriedTodoCards: EventRecord[];
}

export const INITIAL_TRIM_STATE: TrimState = {
  trimLimit: null,
  hiddenLong: false,
  catalog: undefined,
  following: true,
  historyHeld: false,
  keptMessages: 0,
  trimWait: null,
  jumps: 0,
  headAtTurn: false,
  carriedBackground: [],
  carriedTodoCards: [],
};

// What a freshly loaded tail page resets.
export function loadedTrimState(page: EventsPage): Partial<TrimState> {
  return { keptMessages: messagesToKeep(page), trimWait: null, headAtTurn: false, carriedBackground: [], carriedTodoCards: [] };
}

// The carried background events once `batch` has joined `events`: only a report or a stop
// call ends a carried task or replaces its progress.
export function carriedBackgroundAfter(state: TrimState, events: EventRecord[], batch: EventRecord[]): EventRecord[] {
  if (state.carriedBackground.length === 0 || taskEntries(batch).length === 0) return state.carriedBackground;
  return carriedBackgroundEvents(state.carriedBackground, events);
}

// What an older page restores and resets. `folded` is the events with the page ahead of them.
export function olderTrimState(state: TrimState, folded: EventRecord[]): Partial<TrimState> & { events: EventRecord[] } {
  const { events, carried } = restoreTodoCards(folded, state.carriedTodoCards);
  return {
    events,
    carriedTodoCards: carried,
    carriedBackground:
      state.carriedBackground.length > 0 ? carriedBackgroundEvents(state.carriedBackground, events) : state.carriedBackground,
    headAtTurn: false,
    trimWait: null,
  };
}

// The state with its oldest events dropped, where it is over its limit and may be trimmed.
export function trimStream(state: StreamState): StreamState {
  const { trimLimit: limit, trimWait: wait } = state;
  // A page on its way was asked for ahead of the first loaded event.
  if (limit === null || state.events.length <= limit || state.loadingOlder) return state;
  const reading = !state.following || state.historyHeld;
  if (reading && !state.hiddenLong) return state;
  if (wait && wait.limit === limit && state.events.length < wait.length) return state;
  const cut = trimTranscript(state.events, {
    keptMessages: state.keptMessages,
    limit,
    pendingQuestions: state.pendingQuestions,
    session: state.session,
    catalog: state.catalog,
  });
  const length = cut ? cut.events.length : state.events.length;
  // Still over: another try waits until the transcript has grown by a tenth of the limit.
  const trimWait = length > limit ? { limit, length: length + limit / 10 } : null;
  if (!cut) return { ...state, trimWait };
  return {
    ...state,
    events: cut.events,
    hasOlder: true,
    oldestSequence: cut.oldestSequence,
    headAtTurn: cut.headAtTurn,
    latestTodo: currentTodoEvent(state.events, state.latestTodo),
    carriedBackground: carriedBackgroundEvents([...state.carriedBackground, ...cut.dropped], cut.events),
    carriedTodoCards: passedTodoCards(state.carriedTodoCards, cut.dropped, cut.oldestSequence),
    trimWait,
    ...(reading ? { following: true, historyHeld: false, jumps: state.jumps + 1 } : null),
  };
}
