import { describe, expect, it } from "vitest";

import { ev } from "../test-helpers";
import { cardKindOf, pairCardKindOf } from "./cardKind";
import { buildTranscriptItems, type LeafItem, type ToolPair } from "./transcript";
import { groupTurns } from "./turns";
import {
  bangCommand,
  isShellNote,
  isUserShellEvent,
  sentShellView,
  type ShellSender,
  shellNotes,
  userShellView,
} from "./userShell";
import { deriveTranscript } from "./transcriptView";
import { workingStep } from "./workingRow";
import type { EventRecord } from "../types";

const sent = (sequence: number, command: string, extra: Record<string, unknown> = { user_shell: true }) =>
  ev(sequence, "user_input", `!${command}`, extra);

const shellCall = (sequence: number, id: string, command: string) =>
  ev(sequence, "tool_call", `$ ${command}`, {
    item_id: id,
    tool_name: "UserShell",
    tool_input: { command },
  });

const shellResult = (sequence: number, id: string, text: string, extra: Record<string, unknown> = {}) =>
  ev(sequence, "tool_result", text, { item_id: id, tool_name: "UserShell", ...extra });

const pairOf = (call: EventRecord | null, result: EventRecord | null): ToolPair => ({
  call,
  result,
  itemId: "c1",
  ts: "t",
  sequence: 1,
});

describe("the human's command pair", () => {
  it("is a card of its own, on the human's side", () => {
    const call = shellCall(1, "c1", "ls");
    expect(isUserShellEvent(call)).toBe(true);
    expect(cardKindOf(call)).toBe("user_shell");
    expect(pairCardKindOf(pairOf(call, shellResult(2, "c1", "a")))).toBe("user_shell");

    const turns = groupTurns(buildTranscriptItems([call, shellResult(2, "c1", "a\n", { ended: true, is_error: false })]));
    expect(turns.map((turn) => turn.kind)).toEqual(["user"]);
  });

  it("never joins an agent's run of tool calls", () => {
    const events = [
      ev(1, "tool_call", "Bash", { item_id: "a1", tool_name: "Bash" }),
      ev(2, "tool_result", "x", { item_id: "a1", tool_name: "Bash" }),
      shellCall(3, "c1", "ls"),
      shellResult(4, "c1", "a", { ended: true, is_error: false }),
      ev(5, "tool_call", "Bash", { item_id: "a2", tool_name: "Bash" }),
    ];
    const items = buildTranscriptItems(events);
    expect(items.map((item) => item.kind)).toEqual(["tool_run", "pair", "tool_run"]);
  });

  it("is not the step the working row names, and the model is not thinking while it runs", () => {
    const events = [ev(1, "user_input", "go"), shellCall(2, "c1", "sleep 5")];
    const turns = groupTurns(buildTranscriptItems(events));
    expect(workingStep(turns, events)).toBeNull();
    // Without the command the model is thinking after a message.
    const message = [ev(1, "user_input", "go")];
    expect(workingStep(groupTurns(buildTranscriptItems(message)), message)).toBe("Thinking");
  });
});

describe("how a command stands", () => {
  const call = shellCall(1, "c1", "make test");

  it("runs while its session lives and has no result that says it ended", () => {
    expect(userShellView(pairOf(call, null), true).state).toBe("running");
    // Pieces of output stream before the result that ends it.
    const piece = shellResult(2, "c1", "building\n");
    const view = userShellView(pairOf(call, piece), true);
    expect(view.state).toBe("running");
    expect(view.output).toBe("building\n");
  });

  it("ends with its result, failed or not", () => {
    const ok = shellResult(2, "c1", "ok\n", { ended: true, is_error: false, exit_code: 0, duration_ms: 1500 });
    expect(userShellView(pairOf(call, ok), true)).toEqual({
      command: "make test",
      output: "ok\n",
      state: "done",
      reason: null,
      sender: null,
      exitCode: 0,
      durationMs: 1500,
    });
    const bad = shellResult(2, "c1", "", { ended: true, is_error: true, exit_code: 2 });
    expect(userShellView(pairOf(call, bad), true)).toMatchObject({ state: "failed", exitCode: 2, output: "" });
  });

  it("reads a command with no output as ended, and no exit code as none", () => {
    const silent = shellResult(2, "c1", "", { ended: true, is_error: false });
    const view = userShellView(pairOf(call, silent), true);
    expect(view.state).toBe("done");
    expect(view.exitCode).toBeNull();
  });

  it("finishes with no mark of success where the agent reports no outcome", () => {
    const result = shellResult(9, "c1", "x", { ended: true });
    const view = userShellView(pairOf(call, result), true);
    expect(view.state).toBe("finished");
    expect(view.durationMs).toBe(8000);
  });

  it("is over once its session has exited", () => {
    expect(userShellView(pairOf(call, null), false).state).toBe("ended");
  });

  it("is waiting from the moment it is sent, until the agent shows it", () => {
    const message = sent(1, "ls -l");
    expect(sentShellView(message, null, true)).toMatchObject({ command: "ls -l", state: "waiting", output: "" });
    expect(sentShellView(message, { kind: "refused", reason: "busy" }, true)).toMatchObject({ state: "not_run", reason: "busy" });
    expect(sentShellView(message, null, false).state).toBe("ended");
  });
});

describe("a command sent from Waypoint", () => {
  it("shows at once as a card of the human's, before the agent runs it", () => {
    const items = buildTranscriptItems([sent(1, "ls")]);
    expect(items).toHaveLength(1);
    const [item] = items as LeafItem[];
    expect(item).toMatchObject({ kind: "single", shell: { note: null } });
    expect(cardKindOf(item.event)).toBe("user_shell");
  });

  it("gives way to the call the agent shows, so the command shows once", () => {
    const items = buildTranscriptItems([sent(1, "ls"), shellCall(2, "c1", "ls"), shellResult(3, "c1", "a", { ended: true, is_error: false })]);
    expect(items.map((item) => item.kind)).toEqual(["pair"]);
  });

  it("keeps its place until a queued command runs, after the agent's own work", () => {
    const events = [
      sent(1, "ls"),
      ev(2, "agent_output", "writing", { item_id: "m1" }),
      shellCall(8, "c1", "ls"),
    ];
    expect(buildTranscriptItems(events.slice(0, 2)).map((item) => item.kind)).toEqual(["single", "single"]);
    const items = buildTranscriptItems(events);
    expect(items.map((item) => item.kind)).toEqual(["single", "pair"]);
    expect(items[0]).toMatchObject({ event: { text: "writing" } });
  });

  it("pairs two commands of one text, and two queued commands, in the order sent", () => {
    const events = [
      sent(1, "ls"),
      sent(2, "pwd"),
      sent(3, "ls"),
      shellCall(4, "c1", "pwd"),
      shellCall(5, "c2", "ls"),
    ];
    const items = buildTranscriptItems(events);
    // The first `ls` message gave way to the first `ls` call; the second waits.
    expect(items.map((item) => (item.kind === "single" ? item.event.sequence : `pair-${(item as LeafItem).event.sequence}`))).toEqual([
      3,
      "pair-4",
      "pair-5",
    ]);
  });

  it("marks one the server refused", () => {
    const events = [sent(1, "ls"), ev(2, "system_note", "Command not run: a dialog", { user_shell_refused: 1 })];
    const [item] = buildTranscriptItems(events) as LeafItem[];
    expect(item).toMatchObject({ shell: { note: { kind: "refused", reason: "A dialog" } } });
  });

  it("marks one the agent took but whose output its stream does not show, and never gives it a later call", () => {
    const events = [
      sent(1, "ls"),
      ev(2, "system_note", "Command sent: its output is unavailable", { user_shell_unseen: 1 }),
      sent(3, "ls"),
      shellCall(4, "c1", "ls"),
    ];
    const items = buildTranscriptItems(events);
    expect(items[0]).toMatchObject({ shell: { note: { kind: "unseen", reason: "Its output is unavailable" } } });
    expect(sentShellView(events[0], { kind: "unseen", reason: "x" }, true).state).toBe("sent");
    expect(items.map((item) => item.kind)).toEqual(["single", "single", "pair"]);
  });

  it("knows a note on a command, whatever its reason says", () => {
    const refused = ev(2, "system_note", "Command not run: OpenCode failed to run the command: boom", { user_shell_refused: 1 });
    const unseen = ev(4, "system_note", "Command sent: its output is unavailable", { user_shell_unseen: 3 });
    expect([refused, unseen].map(isShellNote)).toEqual([true, true]);
    expect(isShellNote(ev(5, "system_note", "Turn started"))).toBe(false);
  });

  it("leaves a note on a command out of the v2 transcript, where it would join a run or split a turn", () => {
    const sequences = (view: ReturnType<typeof deriveTranscript>): number[] =>
      view.turns.flatMap((turn) => {
        const items = turn.kind === "rule" ? [turn.item] : turn.items;
        return items.flatMap((item) => ("items" in item ? item.items.map((leaf) => leaf.event.sequence) : [item.event.sequence]));
      });
    const note = ev(4, "system_note", "Command sent: OpenCode failed to run the command", { user_shell_unseen: 1 });
    const inARun = [
      sent(1, "ls"),
      ev(2, "tool_call", "Bash", { item_id: "a1", tool_name: "Bash" }),
      ev(3, "tool_result", "x", { item_id: "a1", tool_name: "Bash" }),
      note,
      ev(5, "tool_call", "Bash", { item_id: "a2", tool_name: "Bash" }),
    ];
    const betweenReplies = [sent(1, "ls"), ev(2, "agent_output", "a"), ev(3, "system_note", note.text, { user_shell_unseen: 1 }), ev(4, "agent_output", "b")];
    for (const density of ["summary", "full"] as const) {
      expect(sequences(deriveTranscript(inARun, density))).not.toContain(4);
      const view = deriveTranscript(betweenReplies, density);
      expect(sequences(view)).not.toContain(3);
      expect(view.turns.map((turn) => turn.kind)).toEqual(["user", "agent"]);
    }
    // The card reads its reason from the note all the same.
    expect(shellNotes(inARun).get(1)).toEqual({ kind: "unseen", reason: "OpenCode failed to run the command" });
  });

  it("still reads a refusal in Summary, which leaves the note out", () => {
    const events = [sent(1, "ls"), ev(2, "system_note", "Command not run: a dialog", { user_shell_refused: 1 })];
    const view = deriveTranscript(events, "summary");
    const items = view.turns.flatMap((turn) => (turn.kind === "rule" ? [] : turn.items));
    expect(items).toHaveLength(1);
    expect(items[0]).toMatchObject({ shell: { note: { kind: "refused", reason: "A dialog" } } });
  });

  it("leaves a refused command to its own card when the same command is sent again and runs", () => {
    const events = [
      sent(1, "ls"),
      ev(2, "system_note", "Command not run: a dialog", { user_shell_refused: 1 }),
      sent(3, "ls"),
      shellCall(4, "c1", "ls"),
      shellResult(5, "c1", "a", { ended: true, is_error: false }),
    ];
    const items = buildTranscriptItems(events);
    // The refused message, its note, and the card the second message gave way to.
    expect(items.map((item) => item.kind)).toEqual(["single", "single", "pair"]);
    expect(items[0]).toMatchObject({ event: { sequence: 1 }, shell: { note: { kind: "refused", reason: "A dialog" } } });
  });

  it("gives a call to the message sent from Waypoint before a plain one of the same command", () => {
    const events = [
      ev(1, "user_input", "!ls"),
      sent(2, "ls"),
      shellCall(3, "c1", "ls"),
      shellResult(4, "c1", "a", { ended: true, is_error: false }),
    ];
    const items = buildTranscriptItems(events);
    // The plain message stays a message for the model; the sent one is the card.
    expect(items.map((item) => item.kind)).toEqual(["single", "pair"]);
    expect(items[0]).toMatchObject({ event: { sequence: 1 } });
    expect((items[0] as LeafItem & { shell?: unknown }).shell).toBeUndefined();
  });

  it("names the session that sent a command, on its waiting card and on the pair that replaces it", () => {
    const from = { user_shell: true, sender_session_id: "s9", sender_title: "Lead" };
    const message = sent(1, "make", from);
    expect(sentShellView(message, null, true).sender).toBe("Lead");
    expect(sentShellView(sent(1, "make", { ...from, sender_title: null }), null, true).sender).toBe("s9");
    expect(sentShellView(sent(1, "make"), null, true).sender).toBeNull();

    const items = buildTranscriptItems([
      message,
      shellCall(2, "c1", "make"),
      shellResult(3, "c1", "ok", { ended: true, is_error: false }),
    ]);
    expect(items).toHaveLength(1);
    const [pair] = items as LeafItem[];
    expect(pair).toMatchObject({ kind: "pair", sentBy: { id: "s9", title: "Lead" } });
    expect(userShellView((pair as { pair: ToolPair }).pair, true, (pair as { sentBy: ShellSender }).sentBy).sender).toBe("Lead");
    // The human's own command names no one.
    const own = buildTranscriptItems([sent(1, "make"), shellCall(2, "c1", "make")]);
    expect((own[0] as { sentBy?: unknown }).sentBy).toBeUndefined();
  });

  it("folds a plain !command message into the card of the command it ran, whatever spelling", () => {
    const events = [
      ev(1, "user_input", "!echo  hi "),
      shellCall(2, "c1", "echo  hi"),
      ev(3, "user_input", "!never run"),
    ];
    const items = buildTranscriptItems(events);
    expect(items.map((item) => item.kind)).toEqual(["pair", "single"]);
    // A message that no call follows is a message, not a waiting command.
    expect((items[1] as LeafItem & { shell?: unknown }).shell).toBeUndefined();
    expect(cardKindOf(events[2])).toBe("user_message");
  });

  it("leaves a message with attachments, and a bare bang, as messages", () => {
    expect(bangCommand(ev(1, "user_input", "!ls", { attachments: [{ id: "a" }] }))).toBeNull();
    expect(bangCommand(ev(1, "user_input", "!"))).toBeNull();
    expect(bangCommand(ev(1, "user_input", "!  "))).toBeNull();
    expect(bangCommand(ev(1, "user_input", "hello !ls"))).toBeNull();
    expect(bangCommand(ev(1, "user_input", "!ls -l"))).toBe("ls -l");
  });
});
