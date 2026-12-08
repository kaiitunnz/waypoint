import { itemIdForEvent, readBackgroundTaskId, readSummary, readToolName, type TaskNotificationKind } from "../events";
import type { EventRecord } from "../types";
import { formatRelativeTime } from "../usage";
import { taskEntries } from "./taskCalls";
import { taskUsageParts } from "./taskNotificationView";
import { commandForEvent, subagentDescription } from "./toolPresentation";
import { categoryOf } from "./toolFamily";
import { buildTranscriptItems, type LeafItem, type ToolPair, type TranscriptItem } from "./transcript";

export type BackgroundStatus = "running" | "completed" | "failed" | "stopped";

export interface BackgroundTask {
  // The launching call's id.
  id: string;
  kind: TaskNotificationKind;
  label: string;
  labelKind: "summary" | "command";
  status: BackgroundStatus;
  startedAt: string;
  endedAt: string | null;
  // "18 tool uses", "2m"; empty while it runs.
  usage: string[];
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

function kindOf(tool: string | null): TaskNotificationKind {
  const category = categoryOf(tool);
  if (category === "monitor") return "monitor";
  return category === "agent" ? "agent" : "background_command";
}

// A call whose result started a task in the background. One still waiting (for approval,
// say) or ending in an error started nothing.
function isLaunch(pair: ToolPair): pair is ToolPair & { result: EventRecord } {
  const { result } = pair;
  return !!result && result.metadata?.is_error !== true && readBackgroundTaskId(result) !== null;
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

function* pairsOf(items: TranscriptItem[]): Generator<ToolPair> {
  const leaves = (list: LeafItem[]) => list.flatMap((leaf) => (leaf.kind === "pair" ? [leaf.pair] : []));
  for (const item of items) {
    if (item.kind === "pair") yield item.pair;
    else if (item.kind === "tool_run" || item.kind === "notification_run") yield* leaves(item.items);
  }
}

// Only the events given are read, so a task launched before them is missed. A `stopped`
// report with no `tool_use_id` is the sweep after a resume: it ends every task of
// its kind launched before it, since their processes went with the session.
export function backgroundTasks(events: readonly EventRecord[], options: { exited?: boolean } = {}): BackgroundTasks {
  const ordered = [...events].sort((a, b) => a.sequence - b.sequence);
  const tasks = new Map<string, BackgroundTask>();
  const launchedAt = new Map<string, number>();
  for (const pair of pairsOf(buildTranscriptItems(ordered))) {
    if (!isLaunch(pair)) continue;
    const origin = pair.call ?? pair.result;
    const kind = kindOf(readToolName(origin));
    tasks.set(pair.itemId, {
      id: pair.itemId,
      kind,
      ...labelOf(pair, kind),
      status: "running",
      startedAt: origin.ts,
      endedAt: null,
      usage: [],
      lastEvent: null,
    });
    launchedAt.set(pair.itemId, origin.sequence);
  }

  for (const entry of taskEntries(ordered)) {
    const task = entry.callId ? tasks.get(entry.callId) : undefined;
    if (entry.type === "stop") {
      if (task?.status === "running") {
        task.status = "stopped";
        task.endedAt = entry.event.ts;
      }
      continue;
    }
    const { note, event } = entry;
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

// What to hold beside `events` so that a task still running is listed as before once a
// trim has dropped these: its launch call and result and its newest progress report.
// `carried` and `events` are read together.
export function carriedTaskEvents(carried: readonly EventRecord[], events: readonly EventRecord[]): EventRecord[] {
  const loaded = new Set(events.map((event) => event.id));
  const all = [...carried.filter((event) => !loaded.has(event.id)), ...events].sort((a, b) => a.sequence - b.sequence);
  const running = new Set(backgroundTasks(all).running.map((task) => task.id));
  const progress = new Map<string, EventRecord>();
  for (const entry of taskEntries(all)) {
    if (entry.type === "report" && entry.callId && running.has(entry.callId) && entry.note.event) progress.set(entry.callId, entry.event);
  }
  const reports = new Set(progress.values());
  const isLaunchEvent = (event: EventRecord) =>
    (event.kind === "tool_call" || event.kind === "tool_result") && running.has(itemIdForEvent(event) ?? "");
  return all.filter((event) => !loaded.has(event.id) && (reports.has(event) || isLaunchEvent(event)));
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
