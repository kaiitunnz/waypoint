import { describe, expect, it } from "vitest";

import { ev, planMetadata } from "../test-helpers";
import { currentTodoEvent } from "../todos";
import type { EventKind, EventRecord, EventsPage, PendingQuestionsSnapshot, SessionRecord } from "../types";
import { backgroundTasks } from "./backgroundTasks";
import { INITIAL_STREAM_STATE, streamReducer, type StreamAction, type StreamState } from "./stream";

type Make = (kind: EventKind, metadata?: Record<string, unknown>, text?: string, status?: string) => EventRecord;

function writer(start = 0): Make {
  let sequence = start;
  return (kind, metadata = {}, text = "x", status = "running") => {
    sequence += 1;
    return ev(sequence, kind, text, { status, ...metadata }, { ts: new Date(Date.UTC(2026, 0, 1, 0, 0, sequence)).toISOString() });
  };
}

// A message, `calls` calls, a reply and the note that ends the turn. `first` writes what
// follows the message.
function turn(make: Make, name: string, calls = 5, first: () => EventRecord[] = () => []): EventRecord[] {
  const events = [make("user_input", {}, name), ...first()];
  for (let index = 0; index < calls; index += 1) {
    const id = `${name}-${index}`;
    events.push(make("tool_call", { item_id: id, tool_name: "Bash" }), make("tool_result", { item_id: id, tool_name: "Bash" }));
  }
  events.push(make("agent_output", { item_id: `${name}-reply` }, `${name} done`), make("system_note", {}, "turn over", "idle"));
  return events;
}

const history = (make: Make, count: number, calls = 5) => Array.from({ length: count }, (_, index) => turn(make, `t${index}`, calls)).flat();

const page = (events: EventRecord[], has_more: boolean): EventsPage => ({ events, has_more, latest_todo: null, pending_questions: null });
const session = { id: "s1", permission_mode: "default" } as SessionRecord;

const apply = (state: StreamState, ...actions: StreamAction[]) => actions.reduce(streamReducer, state);
const loaded = (events: EventRecord[], has_more = false) => apply(INITIAL_STREAM_STATE, { type: "loaded", session, page: page(events, has_more) });
const trim = (limit: number | null, hiddenLong = false): StreamAction => ({ type: "trimPolicy", limit, hiddenLong });

describe("streamReducer trim", () => {
  const make = writer();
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
    const opened = apply(INITIAL_STREAM_STATE, { type: "loaded", session, page: page(events.slice(-13 * 6), true) });
    const state = apply(opened, { type: "events", events: history(writer(500), 8) }, trim(160));
    // Six turns of 7 messages on the first page: six turns stay.
    expect(state.events).toHaveLength(13 * 6);
  });

  it("keeps the plan and the question the session has waiting", () => {
    const make = writer();
    const plan = [make("user_input"), make("system_note", planMetadata("plan-1"), "plan", "idle")];
    const planning = { ...session, permission_mode: "plan" } as SessionRecord;
    const planned = apply(
      INITIAL_STREAM_STATE,
      { type: "loaded", session: planning, page: page([], false) },
      { type: "events", events: [...plan, ...history(make, 12)] },
      trim(60),
    );
    expect(planned.events).toContainEqual(plan[1]);

    const asking = writer();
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
    expect(apply(full, trim(null, true)).events).toBe(full.events);
  });

  // The view sets the policy from an effect, which must not be answered by new state.
  it("answers a policy it already holds with the same state", () => {
    const state = apply(full, trim(100));
    expect(apply(state, trim(100))).toBe(state);
  });

  it("trims in the same step as the batch that passes the limit, and keeps the policy over a reset", () => {
    const started = apply(INITIAL_STREAM_STATE, trim(100), { type: "reset" }, { type: "loaded", session, page: page([], false) });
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
    const before = trimmed.oldestSequence!;
    const older = events.filter((event) => event.sequence < before);
    const reading = apply(
      trimmed,
      { type: "following", following: false },
      { type: "olderRequested" },
      { type: "older", before, page: page(older, false) },
    );
    expect(reading.events.map((event) => event.id)).toEqual(events.map((event) => event.id));
    expect(apply(reading, { type: "events", events: [make("system_note")] }).events.length).toBeGreaterThan(events.length);
    const back = apply(reading, { type: "following", following: true });
    expect(back.events.length).toBeLessThan(100);
    // Asked for with no return to the end since, as by Show in transcript.
    const short = apply(trimmed, { type: "olderRequested" }, { type: "older", before, page: page(older, false) });
    expect(short.events.map((event) => event.id)).toEqual(events.map((event) => event.id));
  });

  it("waits for an older page on its way, whatever the view", () => {
    const waiting = apply(full, { type: "olderRequested" }, { type: "following", following: false }, { type: "following", following: true });
    expect(apply(waiting, trim(100)).events).toBe(full.events);
    expect(apply(waiting, trim(100, true)).events).toBe(full.events);
    expect(apply(waiting, trim(100), { type: "olderFailed" }).events.length).toBeLessThan(100);
  });

  it("drops an older page asked for before a trim moved the start", () => {
    const first = apply(full, trim(100));
    const stale = apply(first, { type: "older", before: 1, page: page(events.slice(0, 3), false) });
    expect(stale.events).toBe(first.events);
    expect(stale.loadingOlder).toBe(false);
  });

  it("gives up a held place once the tab has been away, and sends the view to the end", () => {
    const up = apply(full, { type: "following", following: false }, trim(100));
    const state = apply(up, trim(100, true));
    expect(state.events.length).toBeLessThan(100);
    expect(state).toMatchObject({ following: true, historyHeld: false, jumps: 1 });
    // Nothing to drop leaves the place and the view alone.
    const small = apply(loaded(turn(writer(), "only", 60)), { type: "following", following: false });
    expect(apply(small, trim(100, true))).toMatchObject({ following: false, jumps: 0 });
  });

  it("tries a transcript it cannot shorten again only after it has grown", () => {
    const make = writer();
    const long = [make("user_input"), ...Array.from({ length: 300 }, (_, index) => make("tool_call", { item_id: `c${index}` }))];
    const state = apply(loaded([]), { type: "events", events: long }, trim(200));
    expect(state.events).toHaveLength(301);
    expect(state.trimWait).toEqual({ limit: 200, length: 401 });
    const more = apply(state, { type: "events", events: [make("tool_call", { item_id: "next" })] });
    expect(more.trimWait).toBe(state.trimWait);
    // Another size is another question.
    expect(apply(more, trim(100)).trimWait).toEqual({ limit: 100, length: 402 });
    const grown = apply(more, { type: "events", events: Array.from({ length: 100 }, (_, index) => make("tool_call", { item_id: `g${index}` })) });
    expect(grown.trimWait).toEqual({ limit: 200, length: 502 });
  });

  describe("a task card updated turn after turn", () => {
    const make = writer();
    const card = (state: string) =>
      make("tool_result", { item_id: "card", item_type: "todo_list", tool_name: "TodoWrite" }, state);
    const events = Array.from({ length: 20 }, (_, index) => turn(make, `c${index}`, 5, () => [card(`${index} done`)])).flat();
    const full = apply(loaded([]), { type: "events", events });
    const trimmed = apply(full, trim(100));

    it("does not hold the cut", () => {
      expect(trimmed.events.length).toBeLessThan(100);
      expect(trimmed.events.some((event) => event.metadata.item_id === "card")).toBe(false);
      expect(currentTodoEvent(trimmed.events, trimmed.latestTodo)?.text).toBe("19 done");
    });

    it("comes back from Load older with its newest state, once", () => {
      const before = trimmed.oldestSequence!;
      const older = events.filter((event) => event.sequence < before);
      const restored = apply(trimmed, { type: "olderRequested" }, { type: "older", before, page: page(older, false) });
      expect(restored.events.map((event) => [event.id, event.text])).toEqual(full.events.map((event) => [event.id, event.text]));
    });
  });

  it("brings an earlier card back in its newest state too, as with a card per turn", () => {
    const make = writer();
    const card = (id: string, state: string) =>
      make("tool_result", { item_id: id, item_type: "todo_list", tool_name: "TodoWrite" }, state);
    // A long turn whose two plans finish near its end, then a short one with a plan of its own.
    const events = [make("user_input"), card("a", "0 of 3"), card("x", "0 of 2")];
    for (let index = 0; index < 40; index += 1) {
      events.push(make("tool_call", { item_id: `l${index}` }), make("tool_result", { item_id: `l${index}` }));
    }
    events.push(card("a", "3 of 3"), card("x", "2 of 2"), make("agent_output", { item_id: "reply" }), make("system_note", {}, "turn over", "idle"));
    events.push(make("user_input"), card("b", "0 of 1"), make("system_note", {}, "turn over", "idle"));
    const full = apply(loaded([]), { type: "events", events });
    const trimmed = apply(full, trim(60));
    expect(trimmed.events.some((event) => event.metadata.item_id === "a")).toBe(false);
    const before = trimmed.oldestSequence!;
    const older = events.filter((event) => event.sequence < before);
    const restored = apply(trimmed, { type: "olderRequested" }, { type: "older", before, page: page(older, false) });
    const stateOf = (id: string) => restored.events.find((event) => event.metadata.item_id === id)?.text;
    expect([stateOf("a"), stateOf("x")]).toEqual(["3 of 3", "2 of 2"]);
    expect(restored.carriedCards).toEqual([]);
  });

  it("holds a card's latest passed state over several trims, and never over a newer one", () => {
    const make = writer();
    const card = (id: string, state: string) =>
      make("tool_result", { item_id: id, item_type: "todo_list", tool_name: "TodoWrite" }, state);
    const calls = (name: string, count: number) =>
      Array.from({ length: count }, (_, index) => [
        make("tool_call", { item_id: `${name}${index}` }),
        make("tool_result", { item_id: `${name}${index}` }),
      ]).flat();
    const done = () => make("system_note", {}, "turn over", "idle");
    const all: EventRecord[] = [];
    const written = (...events: EventRecord[]): StreamAction => {
      all.push(...events);
      return { type: "events", events };
    };
    const paged = (state: StreamState): StreamState => {
      const before = state.oldestSequence!;
      const older = all.filter((event) => event.sequence < before);
      return apply(state, { type: "olderRequested" }, { type: "older", before, page: page(older, false) });
    };
    const stateOf = (state: StreamState, id: string) => state.events.find((event) => event.metadata.item_id === id)?.text;
    const at = (text: string) => all.find((event) => event.text === text)!.sequence;

    const first = apply(
      loaded([]),
      trim(60),
      written(make("user_input"), card("a", "a0"), card("x", "x0"), ...calls("l", 40), card("a", "a1"), card("x", "x1"), done(), make("user_input"), done()),
    );
    // A live update after the trim is newer than what was held.
    expect(stateOf(paged(apply(first, written(card("a", "a-live")))), "a")).toBe("a-live");

    // The second cut is still ahead of x's last update, which the first trim alone held.
    const second = apply(first, written(make("user_input"), ...calls("m", 12), done()));
    expect(second.oldestSequence).toBeGreaterThan(first.oldestSequence!);
    expect(second.oldestSequence).toBeLessThan(at("x1"));
    expect(stateOf(paged(second), "x")).toBe("x1");

    const third = apply(
      second,
      written(make("user_input"), card("a", "a2"), ...calls("n", 40), card("a", "a3"), done(), make("user_input"), done()),
    );
    expect(third.oldestSequence).toBeGreaterThan(at("a2"));
    const restored = paged(third);
    expect([stateOf(restored, "a"), stateOf(restored, "x")]).toEqual(["a3", "x1"]);
  });

  it("keeps the newest task snapshot when its turn goes", () => {
    const make = writer();
    const todo = [make("user_input"), make("tool_call", { item_id: "todo", tool_name: "TodoWrite" })];
    todo.push(make("system_note", {}, "turn over", "idle"));
    const state = apply(loaded([]), { type: "events", events: [...todo, ...history(make, 12)] }, trim(60));
    expect(state.events).not.toContainEqual(todo[1]);
    expect(currentTodoEvent(state.events, state.latestTodo)).toEqual(todo[1]);
  });

  describe("running background tasks", () => {
    const make = writer();
    const launch = [
      make("user_input"),
      make("tool_call", { item_id: "mon", tool_name: "Monitor" }),
      make("tool_result", { item_id: "mon", tool_name: "Monitor", background_task_id: "task-1" }),
      make("system_note", {}, "turn over", "idle"),
    ];
    const all = [...launch, ...history(make, 12)];
    const trimmed = apply(loaded([]), { type: "events", events: all }, trim(60));
    const listed = (state: StreamState) => backgroundTasks([...state.carriedTasks, ...state.events]);
    const report = make(
      "system_note",
      { method: "claude.task_notification", task_notification: { version: 1, id: "n1", kind: "monitor", task_id: "task-1", status: "completed" } },
    );

    it("stays listed after its launch is trimmed, and leaves when its end arrives", () => {
      expect(trimmed.events).not.toContainEqual(launch[1]);
      expect(trimmed.carriedTasks.map((event) => event.id)).toEqual([launch[1].id, launch[2].id]);
      expect(listed(trimmed).running.map((task) => task.id)).toEqual(["mon"]);
      const ended = apply(trimmed, { type: "events", events: [report] });
      expect(ended.carriedTasks).toEqual([]);
      expect(listed(ended).running).toEqual([]);
    });

    it("is listed once when Load older brings its launch back", () => {
      const before = trimmed.oldestSequence!;
      const restored = apply(trimmed, { type: "olderRequested" }, { type: "older", before, page: page(all.filter((e) => e.sequence < before), false) });
      expect(restored.carriedTasks).toEqual([]);
      expect(listed(restored).running).toHaveLength(1);
    });

    it("leaves when its stop call arrives", () => {
      const stop = writer(500)("tool_result", { item_id: "stop", tool_name: "TaskStop", stopped_task_id: "task-1" });
      const ended = apply(trimmed, { type: "events", events: [stop] });
      expect(ended.carriedTasks).toEqual([]);
      expect(listed(ended).running).toEqual([]);
    });

    it("keeps its newest progress report, replaced as newer ones arrive", () => {
      const make = writer();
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
        make("system_note", {}, "turn over", "idle"),
      ];
      const state = apply(loaded([]), { type: "events", events: [...opening, ...history(make, 12)] }, trim(60));
      expect(state.carriedTasks.map((event) => event.id)).toEqual([opening[1].id, opening[2].id, opening[4].id]);
      expect(state.events).not.toContainEqual(opening[4]);
      expect(listed(state).running[0].lastEvent).toBe("PASS 2/3");

      const before = state.oldestSequence!;
      const older = [...opening, ...history(writer(opening.length), 12)].filter((event) => event.sequence < before);
      const restored = apply(state, { type: "olderRequested" }, { type: "older", before, page: page(older, false) });
      expect(restored.carriedTasks).toEqual([]);
      expect(listed(restored).running).toHaveLength(1);
      expect(listed(restored).running[0].lastEvent).toBe("PASS 2/3");

      const newer = progress("PASS 3/3");
      const next = apply(state, { type: "events", events: [newer] });
      expect(next.carriedTasks.map((event) => event.id)).toEqual([opening[1].id, opening[2].id]);
      expect(listed(next).running[0].lastEvent).toBe("PASS 3/3");
    });

    it("is carried through a later trim, and not once finished", () => {
      const make = writer(1000);
      const more = Array.from({ length: 12 }, (_, index) => turn(make, `later${index}`)).flat();
      const again = apply(trimmed, { type: "events", events: more }, trim(60));
      expect(again.oldestSequence).toBeGreaterThan(trimmed.oldestSequence!);
      expect(listed(again).running.map((task) => task.id)).toEqual(["mon"]);
      const done = apply(loaded([]), { type: "events", events: [...launch, report, ...history(writer(2000), 12)] }, trim(60));
      expect(done.carriedTasks).toEqual([]);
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
  return page(out, all.some((event) => event.sequence < (out[0]?.sequence ?? before)));
}

// Interleaved replies, calls, results, approvals and turn ends, as concurrent tools write them.
function randomStream(seed: number): EventRecord[] {
  let state = seed;
  const random = (below: number) => {
    state = (state * 48271) % 2147483647;
    return state % below;
  };
  const make = writer();
  const events: EventRecord[] = [];
  const replies: string[] = [];
  const calls: string[] = [];
  let next = 0;
  // One task card for the whole session, as Claude writes it, or one per turn, as Codex does.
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
      events.push(make("tool_result", { item_id: `card-${cards}`, item_type: "todo_list", tool_name: "TodoWrite" }, `todos ${step}`));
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
      const cut = state.oldestSequence!;
      const atOnce = apply(state, { type: "olderRequested" }, { type: "older", before: cut, page: page(all.filter((event) => event.sequence < cut), false) });
      expect(shape(atOnce.events), `seed ${seed}`).toEqual(shape(whole.events));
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
