import type { WorkspaceGitFileStatus } from "../api";
import { changeLetter, CHANGE_LETTER_LABEL, type ChangeLetter } from "../session/changesSummary";
import { relativeToCwd, splitPath } from "../workspacePaths";
import { ancestorDirs, parentDir } from "./tree";

export type GitBadgeKind = "modified" | "added" | "deleted" | "renamed" | "untracked";

export interface GitBadge {
  letter: ChangeLetter;
  kind: GitBadgeKind;
}

const BADGE_KIND: Record<ChangeLetter, GitBadgeKind> = {
  U: "untracked",
  A: "added",
  C: "added",
  D: "deleted",
  R: "renamed",
  M: "modified",
};

// A changed file's letter and the kind that colours it: untracked first, then the staged column, then
// the working tree.
export function gitBadge(file: WorkspaceGitFileStatus): GitBadge {
  const letter = changeLetter(file);
  return { letter, kind: BADGE_KIND[letter] };
}

export function isStaged(file: WorkspaceGitFileStatus): boolean {
  return !file.untracked && file.indexStatus !== " ";
}

export function isUnstaged(file: WorkspaceGitFileStatus): boolean {
  return file.untracked || file.worktreeStatus !== " ";
}

export interface ChangeGroups {
  staged: WorkspaceGitFileStatus[];
  unstaged: WorkspaceGitFileStatus[];
  // The group labels show only where both groups have files.
  showLabels: boolean;
}

// A file staged and edited since is in both groups.
export function splitChanges(files: readonly WorkspaceGitFileStatus[]): ChangeGroups {
  const staged = files.filter(isStaged);
  const unstaged = files.filter(isUnstaged);
  return { staged, unstaged, showLabels: staged.length > 0 && unstaged.length > 0 };
}

export interface CappedChanges {
  staged: WorkspaceGitFileStatus[];
  unstaged: WorkspaceGitFileStatus[];
  // Rows left out of the groups above. Rows, not files: a file in both groups is two rows.
  hidden: number;
  // The rows outnumber the limit, so the list has a way to show more or fewer.
  overflows: boolean;
}

// The rows a Changes list shows under a row limit: the first `limit` of them, staged first, until the
// list is expanded. No limit shows every row.
export function capChanges(groups: ChangeGroups, limit: number | undefined, expanded: boolean): CappedChanges {
  const total = groups.staged.length + groups.unstaged.length;
  const overflows = limit !== undefined && total > limit;
  if (!overflows || expanded) return { staged: groups.staged, unstaged: groups.unstaged, hidden: 0, overflows };
  const staged = groups.staged.slice(0, limit);
  const unstaged = groups.unstaged.slice(0, Math.max(0, limit - staged.length));
  return { staged, unstaged, hidden: total - staged.length - unstaged.length, overflows };
}

// What a Changes pane says where it has no files to list.
export type ChangesStatus = "loading" | "unreadable" | "unavailable" | "clean";

export const CHANGES_STATUS_LABEL: Record<ChangesStatus, string> = {
  loading: "Loading…",
  unreadable: "Git status could not be read",
  unavailable: "Git status is not available here",
  clean: "No changes",
};

export function changesStatus(git: { enabled: boolean } | null, settled: boolean): ChangesStatus {
  if (git === null) return settled ? "unreadable" : "loading";
  return git.enabled ? "clean" : "unavailable";
}

// The tooltip of a renamed file's row: where it came from.
export function renameTitle(file: { path: string; oldPath: string | null }): string | undefined {
  return file.oldPath && file.oldPath !== file.path ? `${file.oldPath} → ${file.path}` : undefined;
}

// What kind of change a file is and which group's diff is showing: "Modified · staged".
export function changeFacts(file: WorkspaceGitFileStatus, staged: boolean): string {
  const { letter, kind } = gitBadge(file);
  const what = kind === "renamed" && file.oldPath ? `Renamed from ${splitPath(file.oldPath).base}` : CHANGE_LETTER_LABEL[letter];
  return `${what} · ${staged ? "staged" : "unstaged"}`;
}

// The row the Changes tab has open: a file and the group whose diff it shows.
export interface ChangeSelection {
  path: string;
  staged: boolean;
}

// The selection against the groups as they stand: kept where its row is still listed, else the same
// file's row in the other group, else the first row (staged first), else none.
export function resolveChangeSelection(selection: ChangeSelection | null, groups: ChangeGroups): ChangeSelection | null {
  const listed = (staged: boolean, path: string) => (staged ? groups.staged : groups.unstaged).some((file) => file.path === path);
  if (selection && listed(selection.staged, selection.path)) return selection;
  if (selection && listed(!selection.staged, selection.path)) return { path: selection.path, staged: !selection.staged };
  const first = groups.staged[0] ?? groups.unstaged[0];
  return first ? { path: first.path, staged: groups.staged[0] === first } : null;
}

// Every folder holding a changed file, as the paths the tree uses ("a", "a/b").
export function dirtyDirs(files: readonly WorkspaceGitFileStatus[]): Set<string> {
  const dirs = new Set<string>();
  for (const file of files) {
    for (const dir of ancestorDirs(parentDir(file.path))) dirs.add(dir);
  }
  return dirs;
}

export function indexByPath(files: readonly WorkspaceGitFileStatus[]): Map<string, WorkspaceGitFileStatus> {
  const map = new Map<string, WorkspaceGitFileStatus>();
  for (const file of files) map.set(file.path, file);
  return map;
}

// A path as a file name and its folder, which has no trailing slash.
export function splitDir(path: string): { name: string; dir: string } {
  const dir = parentDir(path);
  return { name: dir ? path.slice(dir.length + 1) : path, dir };
}

// The path git lists for a file as the transcript prints it, absolute or relative to the workspace root
// `root`; null where git lists no such file, as for a deleted file git no longer reports.
export function listedChange(listed: { has(path: string): boolean }, printed: string, root: string): string | null {
  const path = relativeToCwd(printed, root).replace(/^(\.\/)+/, "");
  return path !== "." && listed.has(path) ? path : null;
}
