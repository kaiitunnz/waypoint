import { afterEach, describe, expect, it, vi } from "vitest";

import type { EventRecord } from "../types";
import { ev } from "../test-helpers";
import { backgroundCountText, backgroundStatusLine, backgroundTasks } from "./backgroundTasks";

let sequence = 0;
const next = () => (sequence += 1);

const call = (toolUseId: string, tool: string, input: Record<string, unknown>, summary?: string): EventRecord =>
  ev(next(), "tool_call", "", { method: "assistant.tool_use", item_id: toolUseId, tool_use_id: toolUseId, tool_name: tool, payload: { input }, summary });

const result = (toolUseId: string, text: string, extra: Record<string, unknown> = {}): EventRecord =>
  ev(next(), "tool_result", text, { method: "user.tool_result", item_id: toolUseId, tool_use_id: toolUseId, is_error: false, ...extra });

const note = (payload: Record<string, unknown>): EventRecord =>
  ev(next(), "system_note", "", {
    method: "claude.task_notification",
    item_type: "task_notification",
    task_notification: { version: 1, id: `n${sequence}`, ...payload },
  });

const bashLaunch = (toolUseId: string, taskId: string, command = "sleep 600", summary = "Wait for the next cycle") => [
  call(toolUseId, "Bash", { command, run_in_background: true }, summary),
  result(toolUseId, "started", { background_task_id: taskId }),
];

const agentLaunch = (toolUseId: string, taskId: string, description = "Survey the settings modal") => [
  call(toolUseId, "Agent", { description, prompt: "..." }),
  result(toolUseId, "launched", { result_deferred: true, background_task_id: taskId }),
];

const monitorLaunch = (toolUseId: string, taskId: string) => [
  call(toolUseId, "Monitor", { command: "tail -f log", description: "PR checks" }),
  result(toolUseId, "started", { background_task_id: taskId }),
];

const stopped = (toolUseId: string, taskId: string): EventRecord => result(toolUseId, "stopped", { stopped_task_id: taskId });

describe("backgroundTasks", () => {
  it("has none for a session that ran only foreground calls", () => {
    sequence = 0;
    const events = [call("t1", "Bash", { command: "ls" }), result("t1", "a b c"), call("t2", "Agent", { description: "x" }), result("t2", "report")];
    expect(backgroundTasks(events)).toEqual({ running: [], finished: [] });
  });

  it("lists a background command, a subagent and a monitor as running from their launch", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), ...agentLaunch("a1", "agent1"), ...monitorLaunch("m1", "mon1")];
    const { running, finished } = backgroundTasks(events);
    expect(finished).toEqual([]);
    expect(running.map((task) => [task.id, task.kind, task.label])).toEqual([
      ["b1", "background_command", "Wait for the next cycle"],
      ["a1", "agent", "Survey the settings modal"],
      ["m1", "monitor", "PR checks"],
    ]);
  });

  it("labels a launch without a description by its command", () => {
    sequence = 0;
    const events = [call("b1", "Bash", { command: "npm run dev\n--port 3000", run_in_background: true }), result("b1", "started", { background_task_id: "x1" })];
    expect(backgroundTasks(events).running[0].label).toBe("npm run dev");
  });

  it("finishes a task when its notification names the launching call", () => {
    sequence = 0;
    const events = [
      ...agentLaunch("a1", "agent1"),
      note({ task_id: "agent1", tool_use_id: "a1", kind: "agent", status: "completed", summary: "Agent finished", usage: { tool_uses: 18, duration_ms: 120000 } }),
    ];
    const { running, finished } = backgroundTasks(events);
    expect(running).toEqual([]);
    expect(finished).toHaveLength(1);
    expect(finished[0]).toMatchObject({ id: "a1", status: "completed", usage: ["18 tool uses", "2m"] });
    expect(finished[0].endedAt).not.toBeNull();
  });

  it("finishes a task whose notification names only the task, through the launch's own id", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), note({ task_id: "bcmd1", kind: "background_command", status: "failed", summary: "Background command failed" })];
    expect(backgroundTasks(events).finished.map((task) => [task.id, task.status])).toEqual([["b1", "failed"]]);
  });

  it("lists a foreground Bash the CLI moved to the background after its timeout", () => {
    sequence = 0;
    const events = [call("b1", "Bash", { command: "npm test" }, "Run the tests"), result("b1", "moved to the background", { background_task_id: "bcmd1" })];
    expect(backgroundTasks(events).running.map((task) => [task.id, task.kind, task.label])).toEqual([["b1", "background_command", "Run the tests"]]);
  });

  it("lists only the calls whose result names a task, whatever their text or input says", () => {
    sequence = 0;
    const events = [
      call("b1", "Bash", { command: "npm run dev", run_in_background: true }),
      result("b1", "Command running in background with ID: bcmd1. Output is being written to: /tmp/bcmd1.output"),
      call("a1", "Agent", { description: "x" }),
      result("a1", "Async agent launched successfully.\nagentId: agent1 (internal ID)", { result_deferred: true }),
      call("m1", "Monitor", { command: "tail -f log", description: "x" }),
      result("m1", "Monitor started (task mon1, expires in 30m)."),
    ];
    expect(backgroundTasks(events)).toEqual({ running: [], finished: [] });
  });

  it("ends a task its own stop call ended, which no notification reports", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), ...monitorLaunch("m1", "mon1"), ...bashLaunch("b2", "bcmd2"), call("s1", "TaskStop", { task_id: "bcmd1" }), stopped("s1", "bcmd1"), stopped("s2", "mon1")];
    const { running, finished } = backgroundTasks(events);
    expect(running.map((task) => task.id)).toEqual(["b2"]);
    expect(finished.map((task) => [task.id, task.status]).sort()).toEqual([
      ["b1", "stopped"],
      ["m1", "stopped"],
    ]);
  });

  it("keeps the end a report gave a task that a later stop names", () => {
    sequence = 0;
    const events = [
      ...bashLaunch("b1", "bcmd1"),
      note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "completed", summary: "done" }),
      stopped("s1", "bcmd1"),
    ];
    expect(backgroundTasks(events).finished.map((task) => [task.id, task.status])).toEqual([["b1", "completed"]]);
  });

  it("ignores a stop of a task the loaded events did not launch", () => {
    sequence = 0;
    expect(backgroundTasks([...bashLaunch("b1", "bcmd1"), stopped("s1", "older")]).running.map((task) => task.id)).toEqual(["b1"]);
  });

  it("learns a task's id from a report that names both, so a later one naming only the task ends it", () => {
    sequence = 0;
    const events = [
      ...agentLaunch("a1", "agent1"),
      note({ task_id: "task9", tool_use_id: "a1", kind: "agent", status: "running", summary: "progress" }),
      note({ task_id: "task9", kind: "agent", status: "completed", summary: "done" }),
    ];
    expect(backgroundTasks(events).finished.map((task) => [task.id, task.status])).toEqual([["a1", "completed"]]);
  });

  it("keeps a monitor running across its events and ends it on its terminal report", () => {
    sequence = 0;
    const launch = monitorLaunch("m1", "mon1");
    const event = note({ task_id: "mon1", kind: "monitor", summary: 'Monitor event: "e2e"', event: "PASS" });
    let { running } = backgroundTasks([...launch, event]);
    expect(running).toHaveLength(1);
    expect(running[0].lastEvent).toBe("PASS");
    const ended = backgroundTasks([...launch, event, note({ task_id: "mon1", tool_use_id: "m1", kind: "monitor", status: "completed", summary: "Monitor stream ended" })]);
    running = ended.running;
    expect(running).toEqual([]);
    expect(ended.finished[0].status).toBe("completed");
  });

  it("ends every earlier task of its kind on the sweep that follows a resume", () => {
    sequence = 0;
    const events = [
      ...bashLaunch("b1", "bcmd1"),
      ...bashLaunch("b2", "bcmd2"),
      ...agentLaunch("a1", "agent1"),
      note({ task_id: "bcmd1", kind: "background_command", status: "stopped", summary: "2 background shell command tasks didn't finish before the previous session ended" }),
      ...bashLaunch("b3", "bcmd3"),
    ];
    const { running, finished } = backgroundTasks(events);
    expect(running.map((task) => task.id)).toEqual(["a1", "b3"]);
    expect(finished.map((task) => [task.id, task.status]).sort()).toEqual([
      ["b1", "stopped"],
      ["b2", "stopped"],
    ]);
  });

  it("ignores a report that matches no launch in the loaded events", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), note({ task_id: "older", tool_use_id: "gone", kind: "background_command", status: "completed", summary: "done" })];
    expect(backgroundTasks(events).running.map((task) => task.id)).toEqual(["b1"]);
  });

  it("has nothing running once the session has exited", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), ...agentLaunch("a1", "agent1"), note({ task_id: "agent1", tool_use_id: "a1", kind: "agent", status: "completed", summary: "done" })];
    const { running, finished } = backgroundTasks(events, { exited: true });
    expect(running).toEqual([]);
    expect(finished.map((task) => task.id)).toEqual(["a1"]);
  });

  it("orders finished tasks newest end first", () => {
    sequence = 0;
    const events = [
      ...bashLaunch("b1", "bcmd1"),
      ...bashLaunch("b2", "bcmd2"),
      note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "completed", summary: "one" }),
      note({ task_id: "bcmd2", tool_use_id: "b2", kind: "background_command", status: "completed", summary: "two" }),
    ];
    expect(backgroundTasks(events).finished.map((task) => task.id)).toEqual(["b2", "b1"]);
  });

  it("ends a task on a report whose status is killed, or any other that is not in progress", () => {
    sequence = 0;
    const events = [
      ...bashLaunch("b1", "bcmd1"),
      ...monitorLaunch("m1", "mon1"),
      ...agentLaunch("a1", "agent1"),
      note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "killed", summary: "Background command was stopped" }),
      note({ task_id: "mon1", tool_use_id: "m1", kind: "monitor", status: "timed_out", summary: "Monitor expired" }),
      note({ task_id: "agent1", tool_use_id: "a1", kind: "agent", status: "error", summary: "Agent errored" }),
    ];
    const { running, finished } = backgroundTasks(events);
    expect(running).toEqual([]);
    expect(finished.map((task) => [task.id, task.status]).sort()).toEqual([
      ["a1", "failed"],
      ["b1", "stopped"],
      ["m1", "stopped"],
    ]);
  });

  it("keeps a task running on a report that says it is in progress", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "running", summary: "still going" })];
    expect(backgroundTasks(events).running.map((task) => task.id)).toEqual(["b1"]);
  });

  it("ends only its own task on a stop that names its launching call", () => {
    sequence = 0;
    const events = [
      ...bashLaunch("b1", "bcmd1"),
      ...bashLaunch("b2", "bcmd2"),
      note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "stopped", summary: "Background command was stopped" }),
    ];
    const { running, finished } = backgroundTasks(events);
    expect(running.map((task) => task.id)).toEqual(["b2"]);
    expect(finished.map((task) => task.id)).toEqual(["b1"]);
  });

  it("does not list a launch that errored or has no result yet", () => {
    sequence = 0;
    const denied = [call("d1", "Bash", { command: "npm run dev", run_in_background: true }), result("d1", "The user doesn't want to proceed with this tool use.", { is_error: true })];
    const waiting = [call("w1", "Bash", { command: "npm run dev", run_in_background: true })];
    const failedMonitor = [call("m9", "Monitor", { command: "tail -f log", description: "x" }), result("m9", "Monitor failed to start", { is_error: true })];
    expect(backgroundTasks([...denied, ...waiting, ...failedMonitor])).toEqual({ running: [], finished: [] });
  });

  it("marks a label that comes from the command, not from a description", () => {
    sequence = 0;
    const events = [
      call("b1", "Bash", { command: "npm run dev", run_in_background: true }),
      result("b1", "started", { background_task_id: "x1" }),
      ...bashLaunch("b2", "bcmd2"),
    ];
    expect(backgroundTasks(events).running.map((task) => [task.id, task.labelKind])).toEqual([
      ["b1", "command"],
      ["b2", "summary"],
    ]);
  });

  it("reads events given out of order", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "completed", summary: "done" })];
    expect(backgroundTasks([...events].reverse()).finished.map((task) => task.id)).toEqual(["b1"]);
  });
});

describe("backgroundCountText", () => {
  it("counts the running tasks, else the finished, else says none", () => {
    sequence = 0;
    const events = [...bashLaunch("b1", "bcmd1"), ...bashLaunch("b2", "bcmd2"), note({ task_id: "bcmd1", tool_use_id: "b1", kind: "background_command", status: "completed", summary: "done" })];
    expect(backgroundCountText(backgroundTasks(events))).toBe("1 running");
    expect(backgroundCountText(backgroundTasks(events, { exited: true }))).toBe("1 done");
    expect(backgroundCountText(backgroundTasks([]))).toBe("None");
  });
});

describe("backgroundStatusLine", () => {
  afterEach(() => vi.useRealTimers());
  const at = (iso: string) => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(iso));
  };

  it("says how long ago a running task started, and its latest monitor event", () => {
    sequence = 0;
    const launch = monitorLaunch("m1", "mon1").map((event) => ({ ...event, ts: "2026-01-01T00:00:00Z" }));
    const events = [...launch, note({ task_id: "mon1", kind: "monitor", summary: "event", event: "PASS" })];
    at("2026-01-01T00:05:00Z");
    expect(backgroundStatusLine(backgroundTasks(events).running[0])).toBe("Running, started 5 minutes ago, PASS");
  });

  it("names how a finished task ended, when, and what it used", () => {
    sequence = 0;
    const done = { ...note({ task_id: "agent1", tool_use_id: "a1", kind: "agent", status: "completed", summary: "x", usage: { tool_uses: 18, duration_ms: 120000 } }), ts: "2026-01-01T00:03:00Z" };
    const events = [...agentLaunch("a1", "agent1"), done];
    at("2026-01-01T00:05:00Z");
    expect(backgroundStatusLine(backgroundTasks(events).finished[0])).toBe("Completed 2 minutes ago, 18 tool uses, 2m");
  });
});
