import { EventRecord } from "./types";
import { readToolName } from "./events";

export type TodoStatus = "completed" | "in-progress" | "pending";

export interface TodoEntry {
  text: string;
  status: TodoStatus;
  detail?: string;
}

export const TODO_MARKER: Record<TodoStatus, string> = {
  completed: "✓",
  "in-progress": "◐",
  pending: "○",
};

export const TODO_STATUS_LABEL: Record<TodoStatus, string> = {
  completed: "Done",
  "in-progress": "In progress",
  pending: "Pending",
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

export function isTodoToolEvent(event: EventRecord | null | undefined): boolean {
  if (!event) {
    return false;
  }
  return readTodoEntries(event)?.length ? true : readToolName(event) === "TodoWrite";
}

// A todo snapshot by its marker alone, whether or not its entries parse.
export function isTodoListEvent(event: EventRecord): boolean {
  return event.metadata?.item_type === "todo_list" || readToolName(event) === "TodoWrite";
}

export function readTodoEntries(event: EventRecord | null | undefined): TodoEntry[] | null {
  if (!event) {
    return null;
  }
  const meta = asRecord(event.metadata);
  const payload = asRecord(meta?.payload);
  const input = asRecord(payload?.input) ?? asRecord(meta?.tool_input);
  const item = asRecord(payload?.item);
  const rawTodos =
    (Array.isArray(item?.items) ? item.items : null) ??
    (Array.isArray(input?.todos) ? input.todos : null);
  if (!rawTodos || rawTodos.length === 0) {
    return null;
  }
  const todos = rawTodos
    .filter((entry): entry is Record<string, unknown> => Boolean(entry) && typeof entry === "object")
    .map((entry) => {
      // Cross-backend shapes: Codex's native todo_list items use
      // `text`/`completed`, its update_plan todos and Claude's TodoWrite use
      // `text`/`content` with a `status` that includes `in_progress`. Read all
      // of them so one card renders every backend.
      const content =
        typeof entry.text === "string" && entry.text
          ? entry.text
          : typeof entry.content === "string"
            ? entry.content
            : "";
      let status: TodoStatus;
      if (entry.completed === true || entry.status === "completed") {
        status = "completed";
      } else if (entry.status === "in_progress") {
        status = "in-progress";
      } else {
        status = "pending";
      }
      // While in progress, prefer the present-tense `activeForm` ("Writing
      // the parser") over the imperative subject, matching how Claude renders
      // its own spinner. Carried by both TodoWrite and the Task tools.
      const activeForm = typeof entry.activeForm === "string" ? entry.activeForm : "";
      const text = status === "in-progress" && activeForm ? activeForm : content;
      const detail = typeof entry.description === "string" ? entry.description : undefined;
      return { text, status, detail };
    })
    .filter((entry) => entry.text);
  return todos.length > 0 ? todos : null;
}

export interface TodoProgress {
  todos: TodoEntry[];
  total: number;
  completed: number;
  // The task to surface as "current": the in-progress one, else the first
  // pending one, else null (everything done).
  current: TodoEntry | null;
  allComplete: boolean;
}

export function summarizeTodos(
  todos: TodoEntry[] | null | undefined,
): TodoProgress | null {
  if (!todos || todos.length === 0) {
    return null;
  }
  const completed = todos.filter((todo) => todo.status === "completed").length;
  const current =
    todos.find((todo) => todo.status === "in-progress") ??
    todos.find((todo) => todo.status === "pending") ??
    null;
  return {
    todos,
    total: todos.length,
    completed,
    current,
    allComplete: completed === todos.length,
  };
}

export function todoCountText(progress: Pick<TodoProgress, "completed" | "total">): string {
  return `${progress.completed} of ${progress.total}`;
}

// The newest task snapshot: the latest in the loaded events, or the one the
// server sent with the tail page when that is newer than anything loaded.
export function currentTodoEvent(events: readonly EventRecord[], loaded: EventRecord | null): EventRecord | null {
  let inWindow: EventRecord | null = null;
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (isTodoListEvent(events[index])) {
      inWindow = events[index];
      break;
    }
  }
  if (!inWindow) return loaded;
  return loaded && loaded.sequence > inWindow.sequence ? loaded : inWindow;
}

// A task-progress dismissal the client sent but the server has not confirmed.
export interface PendingTaskDismissal {
  sessionId: string;
  // Null shows the tasks again.
  sequence: number | null;
}

// The dismissal lives on the session record, so it follows the session across
// tabs and devices; an in-flight request wins until it settles, so a session
// frame read before the write commits does not flash the tasks back.
export function dismissedTaskSequence(
  pending: PendingTaskDismissal | null,
  sessionId: string,
  recorded: number | null | undefined,
): number | null {
  return pending?.sessionId === sessionId ? pending.sequence : (recorded ?? null);
}

// Dismissed for this snapshot only: any newer todo shows the tasks again.
export function isTaskProgressDismissed(current: EventRecord | null, dismissedSequence: number | null): boolean {
  return current !== null && current.sequence === dismissedSequence;
}
