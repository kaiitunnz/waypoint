import { describe, expect, it } from "vitest";

import { ev } from "../test-helpers";
import { taskEntries } from "./taskCalls";

const launch = (sequence: number, callId: string, taskId: string) =>
  ev(sequence, "tool_result", "started", { item_id: callId, tool_use_id: callId, background_task_id: taskId });
const stop = (sequence: number, callId: string, taskId: string) =>
  ev(sequence, "tool_result", "stopped", { item_id: callId, tool_use_id: callId, stopped_task_id: taskId });
const report = (sequence: number, payload: { call?: string; task?: string }) =>
  ev(sequence, "system_note", "", {
    method: "task_notification",
    task_notification: { version: 1, id: `n${sequence}`, kind: "agent", tool_use_id: payload.call, task_id: payload.task },
  });

const calls = (events: ReturnType<typeof ev>[]) => taskEntries(events).map((entry) => [entry.type, entry.callId]);

describe("taskEntries", () => {
  it("gives a report the call it names", () => {
    expect(calls([report(1, { call: "a", task: "t1" })])).toEqual([["report", "a"]]);
  });

  it("gives a report that names only its task the call whose launch result named it", () => {
    expect(calls([launch(1, "a", "t1"), report(2, { task: "t1" })])).toEqual([["report", "a"]]);
  });

  it("gives a report the last call that named its task, however it learned it", () => {
    const events = [launch(1, "a", "t1"), report(2, { call: "b", task: "t1" }), report(3, { task: "t1" })];
    expect(calls(events)).toEqual([
      ["report", "b"],
      ["report", "b"],
    ]);
  });

  it("learns a task from a report that names both ids", () => {
    expect(calls([report(1, { call: "a", task: "t1" }), report(2, { task: "t1" })])).toEqual([
      ["report", "a"],
      ["report", "a"],
    ]);
  });

  it("leaves a report whose task is unknown without a call", () => {
    expect(calls([launch(1, "a", "t1"), report(2, { task: "t2" }), report(3, {})])).toEqual([
      ["report", null],
      ["report", null],
    ]);
  });

  it("gives a stop the call that launched the task it names, and none for an unknown task", () => {
    expect(calls([launch(1, "a", "t1"), stop(2, "s1", "t1"), stop(3, "s2", "older")])).toEqual([
      ["stop", "a"],
      ["stop", null],
    ]);
  });

  it("does not know a task before its launch", () => {
    expect(calls([report(1, { task: "t1" }), launch(2, "a", "t1")])).toEqual([["report", null]]);
  });
});
