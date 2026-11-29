import { parseTaskNotification, readSummary, readToolName, type TaskNotificationKind } from "../events";
import type { EventRecord } from "../types";
import { formatRelativeTime } from "../usage";
import { taskUsageParts } from "./taskNotificationView";
import { commandForEvent, subagentDescription, toolInputForEvent } from "./toolPresentation";
import { categoryOf } from "./toolFamily";
import { buildTranscriptItems, type LeafItem, type ToolPair } from "./transcript";

export type BackgroundStatus = "running" | "completed" | "failed" | "stopped";

export interface BackgroundTask {
  // The launching call's id.
  id: string;
  kind: TaskNotificationKind;
  label: string;
  // A command is machine text; a summary is prose.
  labelKind: "summary" | "command";
  status: BackgroundStatus;
  startedAt: string;
  // When the task's end was reported.
  endedAt: string | null;
  // "18 tool uses", "2m"; empty while it runs.
  usage: string[];
  // The latest event a monitor reported.
  lastEvent: string | null;
}

export interface BackgroundTasks {
  // In launch order.
  running: BackgroundTask[];
  // Newest end first.
  finished: BackgroundTask[];
}

// A report with any other status ends its task; Claude also reports `killed`.
const IN_PROGRESS: ReadonlySet<string> = new Set(["running", "pending", "in_progress"]);

function endStatus(status: string | null): BackgroundStatus | null {
  if (!status || IN_PROGRESS.has(status)) return null;
  if (status === "completed") return "completed";
  return status === "failed" || status === "error" ? "failed" : "stopped";
}

// Claude names a launched task in the launch's result text: a background command,
// a monitor and a subagent each use a form of their own.
const TASK_ID_IN_RESULT = [/running in background with ID:\s*([\w-]+)/i, /Monitor started \(task\s+([\w-]+)/i, /agentId:\s*([\w-]+)/i];

function taskIdFromResult(result: EventRecord | null): string | null {
  const text = result?.text ?? "";
  for (const pattern of TASK_ID_IN_RESULT) {
    const found = pattern.exec(text)?.[1];
    if (found) return found;
  }
  return null;
}

function kindOf(tool: string | null): TaskNotificationKind {
  const category = categoryOf(tool);
  if (category === "monitor") return "monitor";
  return category === "agent" ? "agent" : "background_command";
}

// A call that handed its work to the background: its result only acknowledges the
// launch, or it asked to run in the background, or it is a monitor. A call still
// waiting (for approval, say) or whose result is an error started nothing.
function isLaunch(pair: ToolPair): boolean {
  const { call, result } = pair;
  if (!result || result.metadata?.is_error === true) return false;
  if (categoryOf(readToolName(call ?? result)) === "monitor") return true;
  if (result.metadata?.result_deferred === true) return true;
  return call !== null && toolInputForEvent(call)?.run_in_background === true;
}

function labelOf(pair: ToolPair, kind: TaskNotificationKind): Pick<BackgroundTask, "label" | "labelKind"> {
  const call = pair.call;
  if (call) {
    const described = readSummary(call) ?? subagentDescription(call);
    if (described) return { label: described, labelKind: "summary" };
    const command = commandForEvent(call)?.trim().split("\n")[0];
    if (command) return { label: command, labelKind: "command" };
  }
  return { label: kind === "agent" ? "Subagent" : kind === "monitor" ? "Monitor" : "Background command", labelKind: "summary" };
}

function* pairsOf(items: ReturnType<typeof buildTranscriptItems>): Generator<ToolPair> {
  const leaves = (list: LeafItem[]) => list.flatMap((leaf) => (leaf.kind === "pair" ? [leaf.pair] : []));
  for (const item of items) {
    if (item.kind === "pair") yield item.pair;
    else if (item.kind === "tool_run" || item.kind === "notification_run") yield* leaves(item.items);
  }
}

// The background tasks the loaded events show: those launched in the background and
// not yet reported finished. Only the loaded window is seen, so a task launched
// before it is missed. A report that finishes a task names its launching call or the
// task. The sweep that follows a resume is a `stopped` report that names no launching
// call, and ends every task of its kind launched before it, since their processes went
// with the session.
export function backgroundTasks(events: readonly EventRecord[], options: { exited?: boolean } = {}): BackgroundTasks {
  const ordered = [...events].sort((a, b) => a.sequence - b.sequence);
  const tasks = new Map<string, BackgroundTask>();
  const launchedAt = new Map<string, number>();
  const byTaskId = new Map<string, string>();
  for (const pair of pairsOf(buildTranscriptItems(ordered))) {
    if (!isLaunch(pair)) continue;
    const kind = kindOf(readToolName((pair.call ?? pair.result) as EventRecord));
    const taskId = taskIdFromResult(pair.result);
    tasks.set(pair.itemId, {
      id: pair.itemId,
      kind,
      ...labelOf(pair, kind),
      status: "running",
      startedAt: (pair.call ?? pair.result)?.ts ?? "",
      endedAt: null,
      usage: [],
      lastEvent: null,
    });
    launchedAt.set(pair.itemId, (pair.call ?? pair.result)?.sequence ?? 0);
    if (taskId) byTaskId.set(taskId, pair.itemId);
  }

  for (const event of ordered) {
    const note = parseTaskNotification(event);
    if (!note) continue;
    const id = (note.toolUseId && tasks.has(note.toolUseId) ? note.toolUseId : null) ?? (note.taskId ? byTaskId.get(note.taskId) : undefined);
    const task = id ? tasks.get(id) : undefined;
    const status = note.status?.toLowerCase() ?? null;
    const ended = endStatus(status);
    if (task && task.status === "running") {
      if (ended) {
        task.status = ended;
        task.endedAt = event.ts;
        task.usage = taskUsageParts(note.usage);
      } else if (note.event) {
        task.lastEvent = note.event;
      }
    }
    if (status === "stopped" && !note.toolUseId) {
      for (const other of tasks.values()) {
        if (other.status === "running" && other.kind === note.kind && (launchedAt.get(other.id) ?? 0) < event.sequence) {
          other.status = "stopped";
          other.endedAt = event.ts;
        }
      }
    }
  }

  const all = [...tasks.values()];
  return {
    running: options.exited ? [] : all.filter((task) => task.status === "running"),
    finished: all.filter((task) => task.status !== "running").sort((a, b) => (b.endedAt ?? "").localeCompare(a.endedAt ?? "")),
  };
}

export function backgroundCountText({ running, finished }: BackgroundTasks): string {
  if (running.length > 0) return `${running.length} running`;
  return finished.length > 0 ? `${finished.length} done` : "None";
}

const STATUS_WORD: Record<BackgroundStatus, string> = {
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  stopped: "Stopped",
};

// "Running, started 5 minutes ago, PASS", "Completed 2 minutes ago, 18 tool uses, 2m".
export function backgroundStatusLine(task: BackgroundTask): string {
  const head =
    task.status === "running"
      ? `Running, started ${formatRelativeTime(task.startedAt)}`
      : `${STATUS_WORD[task.status]} ${formatRelativeTime(task.endedAt ?? task.startedAt)}`;
  return [head, ...task.usage, ...(task.status === "running" && task.lastEvent ? [task.lastEvent] : [])].join(", ");
}
