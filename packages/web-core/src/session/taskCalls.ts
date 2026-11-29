import { itemIdForEvent, parseTaskNotification, readBackgroundTaskId, readStoppedTaskId, type TaskNotificationView } from "../events";
import type { EventRecord } from "../types";

export type TaskEntry =
  | { type: "report"; event: EventRecord; note: TaskNotificationView; callId: string | null }
  | { type: "stop"; event: EventRecord; callId: string | null };

// The task reports and stops among `events`, in their order, each with the call it belongs
// to. A launch's result names its task. A report names its call, its task or both, and one
// that names only the task belongs to the last call that named it.
export function taskEntries(events: readonly EventRecord[]): TaskEntry[] {
  const callOfTask = new Map<string, string>();
  const entries: TaskEntry[] = [];
  for (const event of events) {
    const started = readBackgroundTaskId(event);
    const launchCall = itemIdForEvent(event);
    if (started && launchCall) callOfTask.set(started, launchCall);
    const stopped = readStoppedTaskId(event);
    if (stopped) entries.push({ type: "stop", event, callId: callOfTask.get(stopped) ?? null });
    const note = parseTaskNotification(event);
    if (!note) continue;
    const callId = note.toolUseId ?? (note.taskId ? (callOfTask.get(note.taskId) ?? null) : null);
    if (note.taskId && callId) callOfTask.set(note.taskId, callId);
    entries.push({ type: "report", event, note, callId });
  }
  return entries;
}
