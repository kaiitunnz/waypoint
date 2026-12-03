import { parentDir } from "./tree";

export type PreviewMode = "content" | "diff";

// Which column of a stacked explorer shows.
export type ExplorerPane = "tree" | "preview";

// Something to show in the explorer: a file (opened in the preview) or a folder (revealed in the tree).
export interface WorkspaceOpen {
  kind: "file" | "dir";
  path: string;
  // A file opens as its Content unless asked for its Diff; a Diff of a file git does not list as
  // changed falls back to its Content once git has answered.
  mode?: PreviewMode;
  // Open the way to the file in the tree and select it; on unless false.
  reveal?: boolean;
}

// What a request changes in the explorer. A folder only reveals itself in the tree; a file also
// opens, as the Content or the Diff it asks for.
export interface OpenPlan {
  kind: WorkspaceOpen["kind"];
  revealDir: string | null;
  pane: ExplorerPane;
  previewMode: PreviewMode;
  // The slice a Diff shows (the working tree against HEAD); undefined leaves the last choice.
  diffStaged: boolean | undefined;
  // The file whose Diff is to be checked against git, or null.
  diffCheck: string | null;
}

export function planOpen(target: WorkspaceOpen): OpenPlan {
  if (target.kind === "dir") {
    return { kind: "dir", revealDir: target.path, pane: "tree", previewMode: "content", diffStaged: undefined, diffCheck: null };
  }
  const diff = target.mode === "diff";
  return {
    kind: "file",
    revealDir: target.reveal === false ? null : parentDir(target.path),
    pane: "preview",
    previewMode: target.mode ?? "content",
    diffStaged: diff ? false : undefined,
    diffCheck: diff ? target.path : null,
  };
}

// Whether the tree's reveal is of the open file, whose row then scrolls into view, and not of a folder
// that happens to hold it.
export function revealsOpenFile(openPath: string | null, revealDir: string | null, revealKind: WorkspaceOpen["kind"]): boolean {
  return revealKind === "file" && openPath !== null && revealDir !== null && parentDir(openPath) === revealDir;
}

// A Diff asked for a file that git does not list as changed shows its Content instead.
export function diffFallsBack(requested: string | null, openPath: string | null, listedAsChanged: boolean): boolean {
  return requested !== null && requested === openPath && !listedAsChanged;
}
