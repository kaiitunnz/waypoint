import { displayAgentFor, humaniseBackend, transportLabel, type BackendCatalog } from "../backends";
import { CLAUDE_MODEL_FAMILY_LABELS, effortLabel, formatResolvedModelLabel } from "../modelDisplay";
import { serverNow } from "../serverClock";
import { shortModelLabel } from "../sessionPresentation";
import type { BackendModelOption, SessionRecord } from "../types";

export type DetailId =
  | "session"
  | "thread"
  | "folder"
  | "agent"
  | "interface"
  | "model"
  | "effort"
  | "profile"
  | "host"
  | "source"
  | "created"
  | "worktree"
  | "branch";

// A machine string (an id, a path, a branch) is mono, cut from the left when long, and
// copyable; a word or a date is plain.
export type DetailKind = "machine" | "text";

export interface DetailRow {
  id: DetailId;
  label: string;
  value: string;
  kind: DetailKind;
  // The model was chosen but the agent has not replied under it yet.
  note?: "unconfirmed";
}

export interface SessionDetailsOptions {
  catalog?: BackendCatalog;
  launchTargetName?: string | null;
  // The branch the workspace is on now. `session.branch` is only the one it launched on.
  liveBranch?: string | null;
  modelOptions?: BackendModelOption[];
  // The id the agent's own CLI resumes the thread by, where the record does not carry it.
  threadId?: string | null;
}

function threadIdOf(session: SessionRecord): string | null {
  const thread = session.transport_state?.thread_id;
  return typeof thread === "string" && thread ? thread : null;
}

const SOURCE_LABEL: Record<SessionRecord["source"], string> = {
  managed: "Managed",
  attached_tmux: "Attached",
  assistant: "Assistant",
  telemetry: "Attached",
};

function formatCreated(iso: string): string {
  const at = new Date(iso);
  if (!Number.isFinite(at.getTime())) return "";
  const sameYear = at.getFullYear() === new Date(serverNow()).getFullYear();
  const day = at.toLocaleDateString("en", sameYear ? { month: "short", day: "numeric" } : { month: "short", day: "numeric", year: "numeric" });
  const time = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  return `${day}, ${time}`;
}

function modelRow(session: SessionRecord, modelOptions: BackendModelOption[]): DetailRow | null {
  const { resolved_model: resolved, model } = session;
  if (resolved) {
    const label = formatResolvedModelLabel(resolved, model, modelOptions);
    const value = label && (CLAUDE_MODEL_FAMILY_LABELS[label] ?? label);
    return value ? { id: "model", label: "Model", value, kind: "text" } : null;
  }
  const value = shortModelLabel(session);
  return value ? { id: "model", label: "Model", value, kind: "text", note: "unconfirmed" } : null;
}

// A fact the session lacks has no row.
export function sessionDetails(session: SessionRecord, options: SessionDetailsOptions = {}): DetailRow[] {
  const { catalog, launchTargetName, liveBranch, modelOptions = [], threadId } = options;
  const assistant = session.source === "assistant";
  const thread = threadIdOf(session) || threadId;
  const profile = session.account_profile_label;
  const branch = liveBranch || session.branch;
  const created = formatCreated(session.created_at);
  // A worktree launch runs in its worktree, so one row says both.
  const inWorktree = !!session.worktree_path && session.worktree_path === session.cwd;
  const rows: (DetailRow | null)[] = [
    { id: "session", label: "Session", value: session.id, kind: "machine" },
    thread ? { id: "thread", label: "Thread", value: thread, kind: "machine" } : null,
    !assistant && session.cwd ? { id: "folder", label: inWorktree ? "Worktree" : "Folder", value: session.cwd, kind: "machine" } : null,
    { id: "agent", label: "Agent", value: humaniseBackend(displayAgentFor(session.backend, session.transport, catalog), catalog), kind: "text" },
    { id: "interface", label: "Interface", value: transportLabel(session.transport, catalog), kind: "text" },
    modelRow(session, modelOptions),
    session.effort ? { id: "effort", label: "Effort", value: effortLabel(session.effort), kind: "text" } : null,
    profile ? { id: "profile", label: "Profile", value: profile, kind: "text" } : null,
    { id: "host", label: "Host", value: launchTargetName || session.launch_target_id || "Local", kind: "text" },
    { id: "source", label: "Source", value: SOURCE_LABEL[session.source], kind: "text" },
    created ? { id: "created", label: "Created", value: created, kind: "text" } : null,
    session.worktree_path && !inWorktree ? { id: "worktree", label: "Worktree", value: session.worktree_path, kind: "machine" } : null,
    branch ? { id: "branch", label: "Branch", value: branch, kind: "machine" } : null,
  ];
  return rows.filter((row): row is DetailRow => row !== null);
}
