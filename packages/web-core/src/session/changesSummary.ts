import type { WorkspaceGitFileStatus, WorkspaceGitStatus } from "../api";

export type ChangeLetter = "M" | "A" | "D" | "R" | "C" | "U";

// What a change letter stands for, as a label for the letter.
export const CHANGE_LETTER_LABEL: Record<ChangeLetter, string> = { M: "Modified", A: "Added", D: "Deleted", R: "Renamed", C: "Copied", U: "Untracked" };

export interface ChangedFile {
  path: string;
  letter: ChangeLetter;
}

export interface ChangesSummary {
  // Distinct changed paths; a file both staged and edited since counts once.
  count: number;
  branch: string | null;
  files: ChangedFile[];
}

// A file's letter from untracked first, then the staged column, then the working tree.
export function changeLetter(file: WorkspaceGitFileStatus): ChangeLetter {
  if (file.untracked) return "U";
  const code = file.indexStatus !== " " ? file.indexStatus : file.worktreeStatus;
  switch (code) {
    case "A":
    case "D":
    case "R":
    case "C":
      return code;
    default:
      return "M";
  }
}

// Null where git status is off or the directory is not a repository.
export function summarizeChanges(status: WorkspaceGitStatus | null): ChangesSummary | null {
  if (!status || !status.enabled) return null;
  const seen = new Set<string>();
  const files: ChangedFile[] = [];
  for (const file of status.files) {
    if (!file.path || seen.has(file.path)) continue;
    seen.add(file.path);
    files.push({ path: file.path, letter: changeLetter(file) });
  }
  return { count: files.length, branch: status.branch, files };
}

export function changesCountText(count: number): string {
  return count === 0 ? "None" : count === 1 ? "1 file" : `${count} files`;
}
