"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type MutableRefObject, type ReactNode } from "react";

import type { WorkspaceGitFileStatus } from "@waypoint/web-core/api";
import { useDiffStats, type DiffStats } from "@waypoint/web-core/hooks/useDiffStats";
import { useWorkspaceDiff, type WorkspaceDiffState } from "@waypoint/web-core/hooks/useWorkspaceDiff";
import { useWorkspaceExplorer, type WorkspaceExplorer } from "@waypoint/web-core/hooks/useWorkspaceExplorer";
import { useWorkspaceTree, type WorkspaceTree } from "@waypoint/web-core/hooks/useWorkspaceTree";
import { statusSignature, type DiffStat } from "@waypoint/web-core/workspace/diffStats";
import { workspaceRawUrl } from "@waypoint/web-core/api";
import { isUnstaged, listedChange, resolveChangeSelection, type ChangeSelection } from "@waypoint/web-core/workspace/gitChanges";
import type { DiffLayout } from "@waypoint/web-core/workspace/diffView";
import type { ExplorerPane, WorkspaceOpen } from "@waypoint/web-core/workspace/openTarget";

import { useShallowStable } from "@/lib/useShallowStable";

// What the screen calls to bring something up in the explorer once it has opened a surface for it.
export interface WorkspaceBridge {
  open: (target: WorkspaceOpen) => void;
  openChange: (path: string) => void;
  // The path git lists for a file as the transcript prints it, null where git lists no such file.
  listedChange: (printed: string, root: string) => string | null;
}

export interface WorkspaceValue {
  sessionId: string;
  explorer: WorkspaceExplorer;
  tree: WorkspaceTree;
  stats: DiffStats;
  // The reader's choice of diff layout, kept across files; null leaves it to the width.
  diffLayout: DiffLayout | null;
  setDiffLayout: (layout: DiffLayout) => void;
  // The Changes tab's own selection, so it never moves the Files tab's open file; the first changed
  // file until another is chosen.
  changeSelection: ChangeSelection | null;
  // Whether the Changes tab is in front, reported by the tab: until it has been, no change is opened
  // by default, and while it is not, its diff is not read again.
  watchChanges: (shown: boolean) => void;
  selectChange: (file: WorkspaceGitFileStatus, staged: boolean) => void;
  changeDiff: WorkspaceDiffState;
  // Where the Changes tab stacks its list and its diff, the one that shows.
  changesPane: ExplorerPane;
  setChangesPane: (pane: ExplorerPane) => void;
  // The URL of a file's raw bytes, for opening it in a tab or showing an image from it.
  rawUrlFor: (path: string) => string;
}

const WorkspaceContext = createContext<WorkspaceValue | null>(null);

// The paths git lists as changed, null until it has been read. It changes only with the set of paths,
// so what reads it, a deleted file's diff link in the transcript, is not drawn again with each refresh.
const ListedChangesContext = createContext<ReadonlySet<string> | null>(null);

export function useListedChanges(): ReadonlySet<string> | null {
  return useContext(ListedChangesContext);
}

export function useWorkspace(): WorkspaceValue {
  const value = useContext(WorkspaceContext);
  if (!value) throw new Error("useWorkspace needs a WorkspaceProvider");
  return value;
}

interface WorkspaceProviderProps {
  host: string;
  token: string;
  sessionId: string;
  // A surface that shows the explorer, or something that reads its git status, is on screen.
  active: boolean;
  // Git and the open diffs are read again when this changes, such as the session's status.
  statusKey: string;
  bridgeRef: MutableRefObject<WorkspaceBridge | null>;
  onAuthFailure?: () => void;
  children: ReactNode;
}

// Sits above the surfaces that show the explorer, so closing the pane or switching tabs keeps its state.
// It wraps the screen's children and holds each hook's result while unchanged, so a Go to file keystroke
// or a streamed event re-renders only the consumers.
export function WorkspaceProvider({ host, token, sessionId, active, statusKey, bridgeRef, onAuthFailure, children }: WorkspaceProviderProps) {
  // Nothing is read before a surface first shows the explorer; it stays loaded after.
  const [enabled, setEnabled] = useState(false);
  if (active && !enabled) setEnabled(true);

  const explorer = useShallowStable(useWorkspaceExplorer({ host, token, sessionId, enabled, active, statusKey, keepGitOnError: true, keepDiffOnRefresh: true }));
  const tree = useShallowStable(
    useWorkspaceTree({
      host,
      token,
      sessionId,
      enabled,
      revealPath: explorer.revealDir,
      revealSeq: explorer.revealSeq,
      refreshSeq: explorer.treeRefreshSeq,
      onRootLoaded: explorer.onRootLoaded,
      onAuthError: onAuthFailure,
    }),
  );
  // Counts and the Changes diff are read again whenever git is: for a refresh and for a new status of the session.
  const refreshKey = `${explorer.treeRefreshSeq}:${statusKey}`;
  const stats = useDiffStats(host, token, sessionId, refreshKey);
  const [diffLayout, setDiffLayout] = useState<DiffLayout | null>(null);
  const [chosenChange, setChosenChange] = useState<ChangeSelection | null>(null);
  const [changesSeen, setChangesSeen] = useState(false);
  const [changesShown, setChangesShown] = useState(false);
  const watchChanges = useCallback((shown: boolean) => {
    setChangesShown(shown);
    if (shown) setChangesSeen(true);
  }, []);
  const changeSelection = useMemo(
    () => (explorer.git === null || (!changesSeen && chosenChange === null) ? chosenChange : resolveChangeSelection(chosenChange, explorer.changes)),
    [explorer.git, explorer.changes, changesSeen, chosenChange],
  );
  const changeDiff = useWorkspaceDiff({
    host,
    token,
    sessionId,
    path: changeSelection?.path ?? null,
    staged: changeSelection?.staged ?? false,
    enabled: enabled && changeSelection !== null,
    active: active && changesShown,
    refreshKey,
    keepOnRefresh: true,
  });
  const [changesPane, setChangesPane] = useState<ExplorerPane>("tree");

  // A diff already read gives its row's counts without a second whole-file fetch.
  const { gitFileMap } = explorer;
  const { record } = stats;
  const recordDiff = useCallback(
    (path: string | null, staged: boolean, data: WorkspaceDiffState["data"]) => {
      const file = data?.files[0];
      const entry = path ? gitFileMap.get(path) : undefined;
      if (!path || !file || !entry) return;
      const stat: DiffStat = { additions: file.additions, deletions: file.deletions };
      record({ path, staged, signature: statusSignature(entry) }, stat);
    },
    [gitFileMap, record],
  );
  useEffect(() => {
    if (explorer.previewMode === "diff") recordDiff(explorer.openPath, explorer.diffStaged, explorer.diff.data);
  }, [explorer.previewMode, explorer.openPath, explorer.diffStaged, explorer.diff.data, recordDiff]);
  useEffect(() => {
    recordDiff(changeSelection?.path ?? null, changeSelection?.staged ?? false, changeDiff.data);
  }, [changeSelection, changeDiff.data, recordDiff]);

  const listedKey = explorer.git === null ? null : [...gitFileMap.keys()].join("\0");
  const listed = useMemo(() => (listedKey === null ? null : new Set(listedKey ? listedKey.split("\0") : [])), [listedKey]);

  const { openTarget } = explorer;
  useEffect(() => {
    bridgeRef.current = {
      open: (target) => {
        setEnabled(true);
        openTarget(target);
      },
      // The working-tree diff, or the staged one where nothing is unstaged.
      openChange: (path) => {
        setEnabled(true);
        const entry = gitFileMap.get(path);
        setChosenChange({ path, staged: entry ? !isUnstaged(entry) : false });
        setChangesPane("preview");
      },
      listedChange: (printed, root) => (listed ? listedChange(listed, printed, root) : null),
    };
    return () => {
      bridgeRef.current = null;
    };
  }, [bridgeRef, openTarget, gitFileMap, listed]);

  const selectChange = useCallback((file: WorkspaceGitFileStatus, staged: boolean) => {
    setChosenChange({ path: file.path, staged });
    setChangesPane("preview");
  }, []);
  const rawUrlFor = useCallback((path: string) => workspaceRawUrl(host, token, sessionId, path), [host, token, sessionId]);

  const value = useMemo<WorkspaceValue>(
    () => ({ sessionId, explorer, tree, stats, diffLayout, setDiffLayout, changeSelection, watchChanges, selectChange, changeDiff, changesPane, setChangesPane, rawUrlFor }),
    [sessionId, explorer, tree, stats, diffLayout, changeSelection, watchChanges, selectChange, changeDiff, changesPane, rawUrlFor],
  );
  return (
    <ListedChangesContext.Provider value={listed}>
      <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>
    </ListedChangesContext.Provider>
  );
}
