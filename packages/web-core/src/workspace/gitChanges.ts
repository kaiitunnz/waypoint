import type { WorkspaceGitFileStatus } from "../api";
import { changeLetter, type ChangeLetter } from "../session/changesSummary";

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

// A changed file's letter and the kind that colours it, read the way the Changes list and the
// tree both do: untracked first, then the staged column, then the working tree.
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

// Every folder holding a changed file, as the paths the tree uses ("a", "a/b").
export function dirtyDirs(files: readonly WorkspaceGitFileStatus[]): Set<string> {
  const dirs = new Set<string>();
  for (const file of files) {
    const parts = file.path.split("/");
    parts.pop();
    let path = "";
    for (const part of parts) {
      path = path ? `${path}/${part}` : part;
      dirs.add(path);
    }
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
  const slash = path.lastIndexOf("/");
  return slash >= 0 ? { name: path.slice(slash + 1), dir: path.slice(0, slash) } : { name: path, dir: "" };
}

// The names that more than one changed path shares, so a list can show the folder only where it tells them apart.
export function sharedNames(paths: readonly string[]): Set<string> {
  const seen = new Set<string>();
  const shared = new Set<string>();
  for (const path of paths) {
    const { name } = splitDir(path);
    if (seen.has(name)) shared.add(name);
    seen.add(name);
  }
  return shared;
}
