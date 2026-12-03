"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { workspaceRawUrl, type WorkspaceGitFileStatus, type WorkspaceGitStatus, type WorkspaceTreePage } from "../api";
import { copyText } from "../clipboard";
import { summarizeChanges } from "../session/changesSummary";
import { sessionFilesHref } from "../shellNav";
import { findKeyAction } from "../workspace/find";
import { dirtyDirs, indexByPath, splitChanges, type ChangeGroups } from "../workspace/gitChanges";
import { mtimeLabel } from "../workspace/preview";
import { parentDir } from "../workspace/tree";
import { useCopied } from "./use-copied";
import { useFocusRefresh } from "./useFocusRefresh";
import { useWorkspaceDiff, type WorkspaceDiffState } from "./useWorkspaceDiff";
import { useWorkspaceFile, type WorkspaceFileState } from "./useWorkspaceFile";
import { useWorkspaceFind, type WorkspaceFind } from "./useWorkspaceFind";
import { useWorkspaceGit } from "./useWorkspaceGit";

export type PreviewMode = "content" | "diff";

// Something to show in the explorer: a file (opened in the preview) or a folder (revealed in the tree).
export interface WorkspaceOpen {
  kind: "file" | "dir";
  path: string;
  // A file opens as its Content unless asked for its Diff; a Diff of a file git does not list as
  // changed falls back to its Content once git has answered.
  mode?: PreviewMode;
  // The staged slice of a Diff, else the working tree against HEAD.
  staged?: boolean;
  // Open the way to the file in the tree and select it; on unless false.
  reveal?: boolean;
}

export interface WorkspaceExplorerOptions {
  host: string;
  token: string;
  sessionId: string;
  // Nothing is read until this is on.
  enabled?: boolean;
  // The explorer is on screen. It reads git and refreshes on a returning window only then; what it
  // holds is kept while it is not.
  active?: boolean;
  // Git is read again when this changes, such as the session's status at the end of a turn.
  statusKey?: string;
  // An open request as props, kept for v1's dock: `revealSeq` repeats a request for the same target.
  initialPath?: string;
  initialDir?: string;
  revealSeq?: number;
}

export interface WorkspaceExplorer {
  root: WorkspaceTreePage["root"] | null;
  onRootLoaded: (root: WorkspaceTreePage["root"]) => void;

  // Git.
  git: WorkspaceGitStatus | null;
  gitSettled: boolean;
  gitFileMap: ReadonlyMap<string, WorkspaceGitFileStatus>;
  dirtyDirs: ReadonlySet<string>;
  changes: ChangeGroups;
  changedCount: number;
  changesCollapsed: boolean;
  toggleChanges: () => void;

  // Go to file.
  filterQuery: string;
  setFilterQuery: (query: string) => void;
  filtering: boolean;
  find: WorkspaceFind;
  onFilterKey: (event: { key: string; preventDefault: () => void }) => void;
  pickFindResult: (path: string) => void;

  // The preview.
  openPath: string | null;
  file: WorkspaceFileState;
  previewMode: PreviewMode;
  setPreviewMode: (mode: PreviewMode) => void;
  diffStaged: boolean;
  diff: WorkspaceDiffState;
  rawUrl: string | null;
  mtime: string | null;
  fullPageHref: string;
  // Which of tree and preview shows where the two stack.
  pane: "tree" | "preview";
  setPane: (pane: "tree" | "preview") => void;

  // Opening.
  selectFile: (path: string) => Promise<void>;
  openFromChanges: (file: WorkspaceGitFileStatus, staged: boolean) => void;
  openTarget: (target: WorkspaceOpen) => void;

  // The tree follows these.
  revealDir: string | null;
  revealSeq: number;
  treeRefreshSeq: number;

  // Refreshing.
  refreshTree: () => void;
  refreshFile: () => void;
  // The file and, in Diff mode, its diff read again.
  refreshPreview: () => void;
  treeRefreshing: boolean;
  fileRefreshing: boolean;

  copyPath: () => Promise<boolean>;
  copyContents: () => Promise<boolean>;
}

const REFRESH_FLASH_MS = 600;
const NO_FILES: readonly WorkspaceGitFileStatus[] = [];

// The state of a workspace explorer apart from its tree: git, the changes list, Go to file, the open
// file and its diff, and the requests to open something. The tree is its own hook so that a screen
// can keep it where it likes.
export function useWorkspaceExplorer({
  host,
  token,
  sessionId,
  enabled = true,
  active = true,
  statusKey = "",
  initialPath,
  initialDir,
  revealSeq: revealSeqProp,
}: WorkspaceExplorerOptions): WorkspaceExplorer {
  const file = useWorkspaceFile(host, token, sessionId);
  const { openPath, openFile, reset: resetFile, silentRefresh } = file;
  const [root, setRoot] = useState<WorkspaceTreePage["root"] | null>(null);
  const [pane, setPane] = useState<"tree" | "preview">("tree");
  const [revealDir, setRevealDir] = useState<string | null>(null);
  const [ownRevealSeq, setOwnRevealSeq] = useState(0);
  const [changesCollapsed, setChangesCollapsed] = useState(false);
  const [treeRefreshSeq, setTreeRefreshSeq] = useState(0);
  const [diffRefreshSeq, setDiffRefreshSeq] = useState(0);
  const treeFlash = useCopied(REFRESH_FLASH_MS);
  const fileFlash = useCopied(REFRESH_FLASH_MS);
  const [filterQuery, setFilterQuery] = useState("");
  const [previewMode, setPreviewMode] = useState<PreviewMode>("content");
  const [diffStaged, setDiffStaged] = useState(false);
  // The file a Diff was asked for, until git has answered whether it is changed.
  const [diffCheck, setDiffCheck] = useState<string | null>(null);
  const filtering = filterQuery.trim().length > 0;

  const { status: git, settled: gitSettled } = useWorkspaceGit({
    host,
    token,
    sessionId,
    refreshKey: `${treeRefreshSeq}:${statusKey}`,
    enabled: enabled && active,
  });
  const gitFiles = git?.enabled ? git.files : null;
  const gitFileMap = useMemo(() => indexByPath(gitFiles ?? NO_FILES), [gitFiles]);
  const dirty = useMemo(() => dirtyDirs(gitFiles ?? NO_FILES), [gitFiles]);
  const changes = useMemo(() => splitChanges(gitFiles ?? NO_FILES), [gitFiles]);
  const changedCount = useMemo(() => summarizeChanges(git)?.count ?? 0, [git]);

  const find = useWorkspaceFind({ host, token, sessionId, query: filterQuery, refreshSeq: treeRefreshSeq });
  const diff = useWorkspaceDiff({
    host,
    token,
    sessionId,
    path: file.openPath,
    staged: diffStaged,
    enabled: enabled && previewMode === "diff",
    // The file's own change time re-reads its diff when the agent edits it.
    refreshKey: `${treeRefreshSeq}:${diffRefreshSeq}:${file.data?.mtime ?? ""}`,
  });

  const applyTarget = useCallback(
    (target: WorkspaceOpen) => {
      if (target.kind === "dir") {
        setRevealDir(target.path);
        setPane("tree");
        return;
      }
      resetFile();
      setPreviewMode(target.mode ?? "content");
      if (target.staged !== undefined) setDiffStaged(target.staged);
      else if (target.mode === "diff") setDiffStaged(false);
      setDiffCheck(target.mode === "diff" ? target.path : null);
      void openFile(target.path);
      setRevealDir(target.reveal === false ? null : parentDir(target.path));
      setPane("preview");
    },
    [resetFile, openFile],
  );

  const openTarget = useCallback(
    (target: WorkspaceOpen) => {
      setOwnRevealSeq((seq) => seq + 1);
      applyTarget(target);
    },
    [applyTarget],
  );

  // v1's dock passes what to open as props; with none, what the explorer holds stays and no
  // folder stays marked.
  useEffect(() => {
    if (initialPath) {
      applyTarget({ kind: "file", path: initialPath, reveal: false });
    } else if (initialDir != null) {
      applyTarget({ kind: "dir", path: initialDir });
    } else {
      setRevealDir(null);
      setPane("tree");
    }
    // `revealSeq` repeats a request for the same target.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialPath, initialDir, revealSeqProp]);

  // A Diff asked for a file git lists as unchanged opens its Content instead; this happens once per
  // request, so a later refresh that clears the status does not move the reader.
  useEffect(() => {
    if (diffCheck === null || !gitSettled) return;
    setDiffCheck(null);
    if (diffCheck === openPath && !gitFileMap.has(diffCheck)) setPreviewMode("content");
  }, [diffCheck, gitSettled, gitFileMap, openPath]);

  const refreshTree = useCallback(() => {
    setTreeRefreshSeq((seq) => seq + 1);
    treeFlash.markCopied();
  }, [treeFlash]);

  const refreshFile = useCallback(() => {
    if (!openPath) return;
    void silentRefresh();
    fileFlash.markCopied();
  }, [openPath, silentRefresh, fileFlash]);
  const refreshPreview = useCallback(() => {
    refreshFile();
    setDiffRefreshSeq((seq) => seq + 1);
  }, [refreshFile]);

  // The usual case is a switch to the terminal, an agent editing files, and a switch back.
  useFocusRefresh(() => {
    void silentRefresh();
    setTreeRefreshSeq((seq) => seq + 1);
  }, enabled && active);

  const selectFile = useCallback(
    async (path: string) => {
      setPreviewMode("content");
      setDiffCheck(null);
      setPane("preview");
      await openFile(path);
    },
    [openFile],
  );

  // From the changes list a file opens on its diff: the staged group shows what is staged, the other
  // the working tree against HEAD. The file is read too, so Content is there and the header has its facts.
  const openFromChanges = useCallback(
    (status: WorkspaceGitFileStatus, staged: boolean) => {
      setDiffStaged(staged);
      setPreviewMode("diff");
      setDiffCheck(null);
      setPane("preview");
      void openFile(status.path);
    },
    [openFile],
  );

  // A found file opens, its folder is revealed in the tree, and the search closes.
  const pickFindResult = useCallback(
    (path: string) => {
      setRevealDir(parentDir(path));
      setFilterQuery("");
      void selectFile(path);
    },
    [selectFile],
  );

  const { matches, active: activeMatch, setActive: setActiveMatch } = find;
  const onFilterKey = useCallback(
    (event: { key: string; preventDefault: () => void }) => {
      const action = findKeyAction(event.key, activeMatch, matches.length);
      if (!action) return;
      event.preventDefault();
      if (action.type === "move") setActiveMatch(action.index);
      else if (action.type === "clear") setFilterQuery("");
      else if (matches[activeMatch]) pickFindResult(matches[activeMatch].path);
    },
    [activeMatch, matches, setActiveMatch, pickFindResult],
  );

  const copyPath = useCallback(() => (openPath ? copyText(openPath) : Promise.resolve(false)), [openPath]);
  const content = file.data?.content;
  const copyContents = useCallback(() => (content ? copyText(content) : Promise.resolve(false)), [content]);

  const toggleChanges = useCallback(() => setChangesCollapsed((collapsed) => !collapsed), []);

  return {
    root,
    onRootLoaded: setRoot,
    git,
    gitSettled,
    gitFileMap,
    dirtyDirs: dirty,
    changes,
    changedCount,
    changesCollapsed,
    toggleChanges,
    filterQuery,
    setFilterQuery,
    filtering,
    find,
    onFilterKey,
    pickFindResult,
    openPath,
    file,
    previewMode,
    setPreviewMode,
    diffStaged,
    diff,
    rawUrl: openPath ? workspaceRawUrl(host, token, sessionId, openPath) : null,
    mtime: file.data ? mtimeLabel(file.data.mtime) : null,
    fullPageHref: sessionFilesHref(sessionId, openPath ?? undefined),
    pane,
    setPane,
    selectFile,
    openFromChanges,
    openTarget,
    revealDir,
    revealSeq: revealSeqProp ?? ownRevealSeq,
    treeRefreshSeq,
    refreshTree,
    refreshFile,
    refreshPreview,
    treeRefreshing: treeFlash.copied,
    fileRefreshing: fileFlash.copied,
    copyPath,
    copyContents,
  };
}
