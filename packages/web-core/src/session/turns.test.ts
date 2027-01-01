import { describe, expect, it } from "vitest";

import { ev } from "../test-helpers";
import { buildTranscriptItems, itemKey, mergeEvents } from "./transcript";
import { groupTurns, keepTurnKeys, lastRunIndex, NO_TURN_KEYS, runCallsOf, turnStartSequence, type TranscriptTurn } from "./turns";

const call = (seq: number, id: string, tool = "Bash") => ev(seq, "tool_call", "", { item_id: id, tool_name: tool });

function turns(events: ReturnType<typeof ev>[]): TranscriptTurn[] {
  return groupTurns(buildTranscriptItems(events));
}
const shape = (list: TranscriptTurn[]) =>
  list.map((turn) => (turn.kind === "rule" ? "rule" : `${turn.kind}:${turn.items.length}`));

describe("groupTurns", () => {
  it("returns no turns for no events", () => {
    expect(groupTurns([])).toEqual([]);
  });

  it("groups consecutive messages of one author", () => {
    expect(
      shape(
        turns([
          ev(1, "user_input", "a"),
          ev(2, "user_input", "b"),
          ev(3, "agent_output", "c"),
          ev(4, "agent_output", "d"),
          ev(5, "user_input", "e"),
        ]),
      ),
    ).toEqual(["user:2", "agent:2", "user:1"]);
  });

  it("keeps tool runs and notes of an agent turn in the turn and routes it", () => {
    const list = turns([ev(1, "agent_output", "looking"), call(2, "a"), ev(3, "agent_output", "done")]);
    expect(shape(list)).toEqual(["agent:3"]);
    expect(list[0]).toMatchObject({ kind: "agent", routed: true });
  });

  it("does not route a turn of plain messages", () => {
    expect(turns([ev(1, "agent_output", "hi")])[0]).toMatchObject({ kind: "agent", routed: false });
  });

  it("stands a system note between turns as a rule", () => {
    expect(
      shape(turns([ev(1, "agent_output", "a"), ev(2, "system_note", "Session attached"), ev(3, "agent_output", "b")])),
    ).toEqual(["agent:1", "rule", "agent:1"]);
  });

  it("stands every system note as a rule, whether or not a task card sits between them", () => {
    expect(
      shape(
        turns([
          ev(1, "system_note", "Restarted session to apply effort change"),
          ev(2, "system_note", "Restarted session with --effort high"),
          ev(3, "system_note", "2 background shell command tasks didn't finish.", { method: "task_notification" }),
          ev(4, "system_note", "Restarted session to apply effort change"),
          ev(5, "system_note", "Restarted session with --effort xhigh"),
        ]),
      ),
    ).toEqual(["rule", "rule", "agent:1", "rule", "rule"]);
  });

  it("leaves out what renders nothing", () => {
    expect(
      shape(
        turns([
          ev(1, "user_input", "a"),
          ev(2, "approval_request", "ok?"),
          ev(3, "agent_output", "   "),
          ev(4, "system_note", "x", { method: "model.change", reason: "initial_mismatch" }),
          ev(5, "user_input", "b"),
        ]),
      ),
    ).toEqual(["user:2"]);
  });

  it("puts your answer to a question on your side", () => {
    expect(shape(turns([ev(1, "agent_output", "q"), ev(2, "user_input", "A", { kind: "ask_user_question_answer" })]))).toEqual([
      "agent:1",
      "user:1",
    ]);
  });

  it("gives each turn a stable key", () => {
    const first = turns([ev(1, "user_input", "a"), ev(2, "agent_output", "b")]);
    const again = turns([ev(1, "user_input", "a"), ev(2, "agent_output", "b"), ev(3, "agent_output", "c")]);
    expect(again.map((turn) => turn.key)).toEqual(first.map((turn) => turn.key));
  });

  it("keeps the key of a message while its deltas stream in", () => {
    const delta = (seq: number, text: string) => ev(seq, "agent_output", text, { item_id: "m" });
    const start = turns([delta(1, "Hi ")]);
    const streamed = turns(mergeEvents([delta(1, "Hi ")], delta(2, "there")));
    expect(streamed.map((turn) => turn.key)).toEqual(start.map((turn) => turn.key));
  });
});

describe("lastRunIndex", () => {
  const sent = (seq: number) => call(seq, `file-${seq}`, "SendUserFile");

  it("finds the turn's last run", () => {
    const list = turns([ev(1, "user_input", "go"), call(2, "a"), ev(3, "agent_output", "done")]);
    expect(lastRunIndex(list[0])).toBe(-1);
    expect(lastRunIndex(list[1])).toBe(0);
  });

  it("passes over a card that follows the run", () => {
    const [turn] = turns([call(1, "a"), sent(2)]);
    expect(turn.kind === "agent" && turn.items.map((item) => runCallsOf(item).length)).toEqual([1, 0]);
    expect(lastRunIndex(turn)).toBe(0);
  });
});

describe("runCallsOf", () => {
  it("counts a tool pair standing alone", () => {
    const [pair] = buildTranscriptItems([call(1, "a")]).flatMap((item) => (item.kind === "tool_run" ? item.items : []));
    expect(runCallsOf(pair)).toEqual([pair]);
  });
});

describe("keepTurnKeys", () => {
  const events = [ev(1, "user_input", "go"), call(2, "a"), call(3, "b"), ev(4, "agent_output", "mid"), call(5, "c"), call(6, "d")];
  const keysOf = (list: TranscriptTurn[]) =>
    list.map((turn) => (turn.kind === "rule" ? [turn.key] : [turn.key, ...turn.items.map(itemKey)]));
  const whole = keepTurnKeys(turns(events), NO_TURN_KEYS);

  it("leaves keys as they are where nothing was dropped or added ahead", () => {
    expect(keysOf(whole.turns)).toEqual(keysOf(turns(events)));
    const more = keepTurnKeys(turns([...events, call(7, "e")]), whole.keys);
    expect(more.turns.map((turn) => turn.key)).toEqual(whole.turns.map((turn) => turn.key));
  });

  it("keeps the key of a turn and a run that lose their first items", () => {
    const cut = keepTurnKeys(turns(events.slice(2)), whole.keys);
    // Each row is a turn's key, then its items'.
    expect(keysOf(cut.turns)[0].slice(0, 2)).toEqual(keysOf(whole.turns)[1].slice(0, 2));
  });

  it("gives a turn that gains items ahead a key it did not have, and holds it", () => {
    const cut = keepTurnKeys(turns(events.slice(2)), whole.keys);
    const restored = keepTurnKeys(turns(events), cut.keys);
    expect(restored.turns[1].key).not.toBe(cut.turns[0].key);
    expect(keepTurnKeys(turns(events), restored.keys).turns[1].key).toBe(restored.turns[1].key);
    expect(new Set(restored.turns.map((turn) => turn.key)).size).toBe(restored.turns.length);
  });

  it("never gives two turns one key when a turn splits", () => {
    const split = [...events.slice(0, 3), ev(35, "user_input", "steer"), ...events.slice(3)];
    const keys = keepTurnKeys(turns(split), whole.keys).turns.map((turn) => turn.key);
    expect(new Set(keys).size).toBe(keys.length);
  });
});

describe("turnStartSequence", () => {
  it("names the event each turn begins with, its first call for a run", () => {
    const events = [ev(1, "user_input", "hi"), call(2, "a"), call(3, "b"), ev(4, "user_input", "more")];
    expect(turns(events).map(turnStartSequence)).toEqual([events[0].sequence, events[1].sequence, events[3].sequence]);
  });

  it("begins a streamed reply where its first piece did", () => {
    const events = [ev(1, "user_input", "hi"), { ...ev(9, "agent_output", "a long reply"), first_sequence: 2 }];
    expect(turns(events).map(turnStartSequence)).toEqual([1, 2]);
  });
});
