import { describe, expect, it } from "vitest";

import { eventsPage, eventWriter, planMetadata, todoMetadata, turnEvents, type EventWriter } from "../test-helpers";
import { currentTodoEvent } from "../todos";
import type { EventRecord, EventsPage, PendingQuestionsSnapshot, SessionRecord } from "../types";
import { backgroundTasks } from "./backgroundTasks";
import { buildCatalog } from "../backends";
import { INITIAL_STREAM_STATE, streamReducer, type StreamAction, type StreamState } from "./stream";

const history = (make: EventWriter, count: number, prefix = "t") =>
  Array.from({ length: count }, (_, index) => turnEvents(make, `${prefix}${index}`, 5)).flat();
const turnOver = (make: EventWriter) => make("system_note", {}, "turn over", "idle");
const session = { id: "s1", backend: "codex", transport: "codex_app_server", permission_mode: "default" } as SessionRecord;

const apply = (state: StreamState, ...actions: StreamAction[]) => actions.reduce(streamReducer, state);
const loaded = (events: EventRecord[], has_more = false) =>
  apply(INITIAL_STREAM_STATE, { type: "loaded", session, page: eventsPage(events, has_more) });
const trim = (limit: number | null): StreamAction => ({ type: "trimLimit", limit });
const hidden: StreamAction = { type: "hiddenLong", hiddenLong: true };

// "Load older", answered with everything ahead of the cursor in one page.
function loadOlder(state: StreamState, all: readonly EventRecord[]): StreamState {
  const before = state.oldestSequence!;
  const page = eventsPage(all.filter((event) => event.sequence < before));
  return apply(state, { type: "olderRequested" }, { type: "older", before, page });
}

describe("streamReducer trim", () => {
  const make = eventWriter();
  const events = history(make, 20);
  const full = apply(loaded([]), { type: "events", events });

  it("drops the oldest turns past the limit while the view follows the end", () => {
    const state = apply(full, trim(100));
    // A turn is 13 events and 7 messages: the 20 a fresh open shows reach into the
    // third turn from the end, which is kept whole.
    expect(state.events).toEqual(events.slice(17 * 13));
    expect(state.hasOlder).toBe(true);
    expect(state.oldestSequence).toBe(state.events[0].sequence);
    expect(state.headAtTurn).toBe(true);
    expect(state.jumps).toBe(0);
  });

  it("keeps as many messages as the page a fresh open loaded", () => {
    const opened = loaded(events.slice(-13 * 6), true);
    const state = apply(opened, { type: "events", events: history(eventWriter(500), 8) }, trim(160));
    // Six turns of 7 messages on the first page: six turns stay.
    expect(state.events).toHaveLength(13 * 6);
  });

  it("keeps the plan and the question the session has waiting", () => {
    const make = eventWriter();
    const plan = [make("user_input"), make("system_note", planMetadata("plan-1"), "plan", "idle")];
    const planning = { ...session, permission_mode: "plan" } as SessionRecord;
    const planned = apply(
      INITIAL_STREAM_STATE,
      { type: "loaded", session: planning, page: eventsPage([]) },
      { type: "events", events: [...plan, ...history(make, 12)] },
      trim(60),
    );
    expect(planned.events).toContainEqual(plan[1]);

    const asking = eventWriter();
    const ask = [
      asking("user_input"),
      asking("tool_call", { item_id: "q", tool_name: "AskUserQuestion", tool_use_id: "q" }, "x", "waiting_input"),
      asking("system_note", { awaiting_answer: true }, "asked", "waiting_input"),
    ];
    const after = history(asking, 12);
    const open = { as_of_sequence: after.at(-1)!.sequence, revision: 1, questions: [{ tool_use_id: "q", availability: "actionable" }] };
    const snapshot = (questions: unknown[]): StreamAction => ({
      type: "pendingQuestions",
      snapshot: { ...open, questions } as unknown as PendingQuestionsSnapshot,
      replace: true,
    });
    const events: StreamAction = { type: "events", events: [...ask, ...after] };
    expect(apply(loaded([]), snapshot(open.questions), events, trim(60)).events).toContainEqual(ask[1]);
    expect(apply(loaded([]), snapshot([]), events, trim(60)).events).not.toContainEqual(ask[1]);
  });

  it("leaves a transcript at or under the limit alone, and every one while trimming is off", () => {
    expect(apply(full, trim(events.length)).events).toBe(full.events);
    expect(apply(full, trim(null))).toBe(full);
    expect(apply(full, trim(null), hidden).events).toBe(full.events);
  });

  it("answers a setting it already holds with the same state", () => {
    const state = apply(full, trim(100));
    expect(apply(state, trim(100), { type: "hiddenLong", hiddenLong: false })).toBe(state);
  });

  it("trims in the same step as the batch that passes the limit, and keeps the settings over a reset", () => {
    const started = apply(INITIAL_STREAM_STATE, trim(100), { type: "reset" }, { type: "loaded", session, page: eventsPage([]) });
    const state = apply(started, { type: "events", events });
    expect(state.events.length).toBeLessThan(100);
    expect(state.events.at(-1)).toEqual(events.at(-1));
  });

  it("holds while the view is scrolled up, and trims once it is back at the end", () => {
    const up = apply(full, { type: "following", following: false }, trim(100));
    expect(up.events).toBe(full.events);
    const back = apply(up, { type: "following", following: true });
    expect(back.events.length).toBeLessThan(100);
  });

  it("holds after Load older until the view leaves the end and comes back", () => {
    const trimmed = apply(full, trim(100));
    const reading = loadOlder(apply(trimmed, { type: "following", following: false }), events);
    expect(reading.events.map((event) => event.id)).toEqual(events.map((event) => event.id));
    expect(apply(reading, { type: "events", events: [make("system_note")] }).events.length).toBeGreaterThan(events.length);
    const back = apply(reading, { type: "following", following: true });
    expect(back.events.length).toBeLessThan(100);
    // Held although the view never left the end.
    const short = loadOlder(trimmed, events);
    expect(short.events.map((event) => event.id)).toEqual(events.map((event) => event.id));
    // A view that goes while following releases that hold.
    expect(apply(short, { type: "following", following: true }).events.length).toBeLessThan(100);
  });

  it("waits for an older page on its way, whatever the view", () => {
    const waiting = apply(full, { type: "olderRequested" }, { type: "following", following: false }, { type: "following", following: true });
    expect(apply(waiting, trim(100)).events).toBe(full.events);
    expect(apply(waiting, trim(100), hidden).events).toBe(full.events);
    expect(apply(waiting, trim(100), { type: "olderFailed" }).events.length).toBeLessThan(100);
  });

  it("drops an older page asked for before a trim moved the start", () => {
    const first = apply(full, trim(100));
    const stale = apply(first, { type: "olderRequested" }, { type: "older", before: 1, page: eventsPage(events.slice(0, 3)) });
    expect(stale.events).toBe(first.events);
    expect(stale.loadingOlder).toBe(false);
  });

  it("gives up a held place once the tab has been hidden long, and sends the view to the end", () => {
    const up = apply(full, { type: "following", following: false }, trim(100));
    const state = apply(up, hidden);
    expect(state.events.length).toBeLessThan(100);
    expect(state).toMatchObject({ following: true, historyHeld: false, jumps: 1 });
    const small = apply(loaded(turnEvents(eventWriter(), "only", 60)), { type: "following", following: false });
    expect(apply(small, trim(100), hidden)).toMatchObject({ following: false, jumps: 0 });
  });

  it("keeps an unanswered approval only where the session takes a reply to it", () => {
    const make = eventWriter();
    // The generic terminal transport reads a request off any output that says "allow".
    const events = [make("user_input"), make("approval_request", {}, "allow"), turnOver(make), ...history(make, 12)];
    const trimmedOn = (transport: string, ...actions: StreamAction[]) =>
      apply(
        INITIAL_STREAM_STATE,
        ...actions,
        { type: "loaded", session: { ...session, transport } as SessionRecord, page: eventsPage([]) },
        { type: "events", events },
        trim(60),
      ).events;
    expect(trimmedOn("tmux")).not.toContainEqual(events[1]);
    expect(trimmedOn("tmux").length).toBeLessThan(60);
    expect(trimmedOn("claude_cli")).toContainEqual(events[1]);
    // The server's catalog outranks the built-in list, and outlives a reset.
    const catalog = buildCatalog([{ id: "other", transport_id: "other", transport_capabilities: { is_structured: true } } as never]);
    expect(trimmedOn("other")).not.toContainEqual(events[1]);
    expect(trimmedOn("other", { type: "catalog", catalog }, { type: "reset" })).toContainEqual(events[1]);
  });

  it("tries a transcript it cannot shorten again only after it has grown", () => {
    const make = eventWriter();
    const long = [make("user_input"), ...Array.from({ length: 300 }, (_, index) => make("tool_call", { item_id: `c${index}` }))];
    const state = apply(loaded([]), { type: "events", events: long }, trim(200));
    expect(state.events).toHaveLength(301);
    expect(state.trimWait).toEqual({ limit: 200, length: 321 });
    const more = apply(state, { type: "events", events: [make("tool_call", { item_id: "next" })] });
    expect(more.trimWait).toBe(state.trimWait);
    // A new limit tries again at once.
    expect(apply(more, trim(100)).trimWait).toEqual({ limit: 100, length: 312 });
    const grown = apply(more, { type: "events", events: Array.from({ length: 20 }, (_, index) => make("tool_call", { item_id: `g${index}` })) });
    expect(grown.trimWait).toEqual({ limit: 200, length: 342 });
  });

  describe("a todo card updated turn after turn", () => {
    const make = eventWriter();
    const events = Array.from({ length: 20 }, (_, index) =>
      turnEvents(make, `c${index}`, 5, "idle", () => [make("tool_result", todoMetadata("card"), `${index} done`)]),
    ).flat();
    const full = apply(loaded([]), { type: "events", events });
    const trimmed = apply(full, trim(100));

    it("does not hold the cut", () => {
      expect(trimmed.events.length).toBeLessThan(100);
      expect(trimmed.events.some((event) => event.metadata.item_id === "card")).toBe(false);
      expect(currentTodoEvent(trimmed.events, trimmed.latestTodo)?.text).toBe("19 done");
    });

    it("comes back from Load older with its newest state, once", () => {
      const restored = loadOlder(trimmed, events);
      expect(restored.events.map((event) => [event.id, event.text])).toEqual(full.events.map((event) => [event.id, event.text]));
    });
  });

  it("brings an earlier card back in its newest state too, as with a card per turn", () => {
    const make = eventWriter();
    const card = (id: string, state: string) => make("tool_result", todoMetadata(id), state);
    // A long turn whose two plans finish near its end, then a short one with a plan of its own.
    const events = [make("user_input"), card("a", "0 of 3"), card("x", "0 of 2")];
    for (let index = 0; index < 40; index += 1) {
      events.push(make("tool_call", { item_id: `l${index}` }), make("tool_result", { item_id: `l${index}` }));
    }
    events.push(card("a", "3 of 3"), card("x", "2 of 2"), make("agent_output", { item_id: "reply" }), turnOver(make));
    events.push(make("user_input"), card("b", "0 of 1"), turnOver(make));
    const trimmed = apply(loaded([]), { type: "events", events }, trim(60));
    expect(trimmed.events.some((event) => event.metadata.item_id === "a")).toBe(false);
    const restored = loadOlder(trimmed, events);
    const stateOf = (id: string) => restored.events.find((event) => event.metadata.item_id === id)?.text;
    expect([stateOf("a"), stateOf("x")]).toEqual(["3 of 3", "2 of 2"]);
    expect(restored.carriedTodoCards).toEqual([]);
  });

  it("carries a card's latest passed state over several trims, and never over a newer one", () => {
    const make = eventWriter();
    const card = (id: string, state: string) => make("tool_result", todoMetadata(id), state);
    const calls = (name: string, count: number) =>
      Array.from({ length: count }, (_, index) => [
        make("tool_call", { item_id: `${name}${index}` }),
        make("tool_result", { item_id: `${name}${index}` }),
      ]).flat();
    const all: EventRecord[] = [];
    const written = (...events: EventRecord[]): StreamAction => {
      all.push(...events);
      return { type: "events", events };
    };
    const stateOf = (state: StreamState, id: string) => state.events.find((event) => event.metadata.item_id === id)?.text;
    const at = (text: string) => all.find((event) => event.text === text)!.sequence;

    const first = apply(
      loaded([]),
      trim(60),
      written(make("user_input"), card("a", "a0"), card("x", "x0"), ...calls("l", 40), card("a", "a1"), card("x", "x1"), turnOver(make), make("user_input"), turnOver(make)),
    );
    // A live update after the trim is newer than what was carried.
    expect(stateOf(loadOlder(apply(first, written(card("a", "a-live"))), all), "a")).toBe("a-live");

    // The second cut is still ahead of x's last update, which the first trim alone carried.
    const second = apply(first, written(make("user_input"), ...calls("m", 12), turnOver(make)));
    expect(second.oldestSequence).toBeGreaterThan(first.oldestSequence!);
    expect(second.oldestSequence).toBeLessThan(at("x1"));
    expect(stateOf(loadOlder(second, all), "x")).toBe("x1");

    const third = apply(
      second,
      written(make("user_input"), card("a", "a2"), ...calls("n", 40), card("a", "a3"), turnOver(make), make("user_input"), turnOver(make)),
    );
    expect(third.oldestSequence).toBeGreaterThan(at("a2"));
    const restored = loadOlder(third, all);
    expect([stateOf(restored, "a"), stateOf(restored, "x")]).toEqual(["a3", "x1"]);
  });

  it("keeps the newest task snapshot when its turn goes", () => {
    const make = eventWriter();
    const todo = [make("user_input"), make("tool_call", { item_id: "todo", tool_name: "TodoWrite" })];
    todo.push(turnOver(make));
    const state = apply(loaded([]), { type: "events", events: [...todo, ...history(make, 12)] }, trim(60));
    expect(state.events).not.toContainEqual(todo[1]);
    expect(currentTodoEvent(state.events, state.latestTodo)).toEqual(todo[1]);
  });

  describe("running background tasks", () => {
    const make = eventWriter();
    const launch = [
      make("user_input"),
      make("tool_call", { item_id: "mon", tool_name: "Monitor" }),
      make("tool_result", { item_id: "mon", tool_name: "Monitor", background_task_id: "task-1" }),
      turnOver(make),
    ];
    const all = [...launch, ...history(make, 12)];
    const trimmed = apply(loaded([]), { type: "events", events: all }, trim(60));
    const listed = (state: StreamState) => backgroundTasks([...state.carriedBackground, ...state.events]);
    const report = make(
      "system_note",
      { method: "claude.task_notification", task_notification: { version: 1, id: "n1", kind: "monitor", task_id: "task-1", status: "completed" } },
    );

    it("stays listed after its launch is trimmed, and leaves when its end arrives", () => {
      expect(trimmed.events).not.toContainEqual(launch[1]);
      expect(trimmed.carriedBackground.map((event) => event.id)).toEqual([launch[1].id, launch[2].id]);
      expect(listed(trimmed).running.map((task) => task.id)).toEqual(["mon"]);
      const ended = apply(trimmed, { type: "events", events: [report] });
      expect(ended.carriedBackground).toEqual([]);
      expect(listed(ended).running).toEqual([]);
    });

    it("is listed once when Load older brings its launch back", () => {
      const restored = loadOlder(trimmed, all);
      expect(restored.carriedBackground).toEqual([]);
      expect(listed(restored).running).toHaveLength(1);
    });

    it("leaves when its stop call arrives", () => {
      const stop = eventWriter(500)("tool_result", { item_id: "stop", tool_name: "TaskStop", stopped_task_id: "task-1" });
      const ended = apply(trimmed, { type: "events", events: [stop] });
      expect(ended.carriedBackground).toEqual([]);
      expect(listed(ended).running).toEqual([]);
    });

    it("keeps its newest progress report, replaced as newer ones arrive", () => {
      const make = eventWriter();
      const progress = (event: string) =>
        make("system_note", {
          method: "claude.task_notification",
          task_notification: { version: 1, id: event, kind: "monitor", task_id: "task-1", event },
        });
      const opening = [
        make("user_input"),
        make("tool_call", { item_id: "mon", tool_name: "Monitor" }),
        make("tool_result", { item_id: "mon", tool_name: "Monitor", background_task_id: "task-1" }),
        progress("PASS 1/3"),
        progress("PASS 2/3"),
        turnOver(make),
      ];
      const all = [...opening, ...history(make, 12)];
      const state = apply(loaded([]), { type: "events", events: all }, trim(60));
      expect(state.carriedBackground.map((event) => event.id)).toEqual([opening[1].id, opening[2].id, opening[4].id]);
      expect(state.events).not.toContainEqual(opening[4]);
      expect(listed(state).running[0].lastEvent).toBe("PASS 2/3");

      const restored = loadOlder(state, all);
      expect(restored.carriedBackground).toEqual([]);
      expect(listed(restored).running).toHaveLength(1);
      expect(listed(restored).running[0].lastEvent).toBe("PASS 2/3");

      const newer = progress("PASS 3/3");
      const next = apply(state, { type: "events", events: [newer] });
      expect(next.carriedBackground.map((event) => event.id)).toEqual([opening[1].id, opening[2].id]);
      expect(listed(next).running[0].lastEvent).toBe("PASS 3/3");
    });

    it("is carried through a later trim, and not once finished", () => {
      const make = eventWriter(1000);
      const again = apply(trimmed, { type: "events", events: history(make, 12, "later") }, trim(60));
      expect(again.oldestSequence).toBeGreaterThan(trimmed.oldestSequence!);
      expect(listed(again).running.map((task) => task.id)).toEqual(["mon"]);
      const done = apply(loaded([]), { type: "events", events: [...launch, report, ...history(eventWriter(2000), 12)] }, trim(60));
      expect(done.carriedBackground).toEqual([]);
    });
  });
});

// The server's page: walking back, `limit` distinct messages and the notes among them.
function serverPage(all: EventRecord[], before: number, limit = 20): EventsPage {
  const seen = new Set<string>();
  const out: EventRecord[] = [];
  let current: string | null = null;
  for (const event of all.filter((event) => event.sequence < before).reverse()) {
    if (event.kind !== "system_note") {
      const key = event.metadata.item_id ? `${event.kind === "agent_output" ? "a" : "t"}:${event.metadata.item_id}` : `s:${event.sequence}`;
      if (key !== current) {
        if (!seen.has(key)) {
          if (seen.size >= limit) break;
          seen.add(key);
        }
        current = key;
      }
    }
    out.push(event);
  }
  out.reverse();
  return eventsPage(out, all.some((event) => event.sequence < (out[0]?.sequence ?? before)));
}

// Interleaved replies, calls, results, approvals and turn ends, as concurrent tools write them.
function randomStream(seed: number): EventRecord[] {
  let state = seed;
  const random = (below: number) => {
    state = (state * 48271) % 2147483647;
    return state % below;
  };
  const make = eventWriter();
  const events: EventRecord[] = [];
  const replies: string[] = [];
  const calls: string[] = [];
  let next = 0;
  // One todo card for the whole session, as Claude writes it, or one per turn, as Codex does.
  let cards = 0;
  for (let step = 0; step < 600; step += 1) {
    const roll = random(20);
    if (roll < 2) events.push(make("user_input"));
    else if (roll < 4) replies.push(`r${(next += 1)}`);
    else if (roll < 8 && replies.length > 0) events.push(make("agent_output", { item_id: replies[random(replies.length)] }, `d${step}`));
    else if (roll < 11) {
      calls.push(`c${(next += 1)}`);
      events.push(make("tool_call", { item_id: calls.at(-1) }));
    } else if (roll < 14 && calls.length > 0) {
      events.push(make("tool_result", { item_id: calls[random(calls.length)], method: "item/commandExecution/outputDelta" }, `o${step}`));
    } else if (roll === 14) events.push(make("approval_request", { approval_id: `p${step}` }));
    else if (roll === 15) events.push(make("system_note", {}, "Approval response sent"));
    else if (roll === 16) {
      events.push(make("system_note", {}, "turn over", "idle"));
      replies.length = 0;
      calls.length = 0;
      if (seed % 2 === 0) cards += 1;
    } else if (roll === 17) {
      events.push(make("tool_result", todoMetadata(`card-${cards}`), `todos ${step}`));
    } else events.push(make("system_note", {}, "note"));
  }
  return events;
}

describe("Load older after a trim", () => {
  const shape = (events: EventRecord[]) => events.map((event) => `${event.id}:${event.text}`);

  it("rebuilds exactly what an untrimmed transcript holds, in one page or many", () => {
    let trims = 0;
    for (let seed = 1; seed <= 150; seed += 1) {
      const all = randomStream(seed);
      const whole = apply(loaded([]), { type: "events", events: all });
      let state = apply(whole, trim(50 + (seed % 7) * 40));
      if (state.events === whole.events) continue;
      trims += 1;
      expect(shape(loadOlder(state, all).events), `seed ${seed}`).toEqual(shape(whole.events));
      for (let pages = 0; state.hasOlder && pages < 100; pages += 1) {
        const before = state.oldestSequence!;
        state = apply(state, { type: "olderRequested" }, { type: "older", before, page: serverPage(all, before) });
      }
      // A reply split between two pages sits where the newer one put it, trim or no trim.
      expect(shape(state.events).sort(), `seed ${seed}`).toEqual(shape(whole.events).sort());
    }
    expect(trims).toBeGreaterThan(100);
  });
});
