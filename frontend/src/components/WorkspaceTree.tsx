"use client";

import { type CSSProperties, useCallback, useEffect, useRef } from "react";

import {
  type WorkspaceGitFileStatus,
  type WorkspaceTreeEntry,
  type WorkspaceTreePage,
} from "@waypoint/web-core/api";
import { useWorkspaceTree } from "@waypoint/web-core/hooks/useWorkspaceTree";
import { gitBadge } from "@waypoint/web-core/workspace/gitChanges";
import { joinPath, type DirState } from "@waypoint/web-core/workspace/tree";
import { FileIcon, FolderIcon } from "@/components/AttachmentTray";

interface WorkspaceTreeProps {
  host: string;
  token: string;
  sessionId: string;
  selectedPath: string | null;
  revealPath?: string | null;
  revealSeq?: number;
  refreshSeq?: number;
  gitStatus?: ReadonlyMap<string, WorkspaceGitFileStatus>;
  dirtyDirs?: ReadonlySet<string>;
  onSelectFile: (path: string) => void;
  onRootLoaded?: (root: WorkspaceTreePage["root"]) => void;
}

export function WorkspaceTree({
  host,
  token,
  sessionId,
  selectedPath,
  revealPath,
  revealSeq,
  refreshSeq,
  gitStatus,
  dirtyDirs,
  onSelectFile,
  onRootLoaded,
}: WorkspaceTreeProps) {
  const { dirs: dirCache, expanded, activeReveal, toggleDir, loadMore, clearReveal } =
    useWorkspaceTree({
      host,
      token,
      sessionId,
      revealPath,
      revealSeq,
      refreshSeq,
      onRootLoaded,
    });

  const selectFile = useCallback(
    (path: string) => {
      clearReveal();
      onSelectFile(path);
    },
    [clearReveal, onSelectFile],
  );

  const rootState = dirCache.get("");
  if (!rootState || (rootState.loading && rootState.entries.length === 0)) {
    return <div className="wp-tree-loading">Loading…</div>;
  }
  if (rootState.error) {
    return <div className="wp-tree-error">{rootState.error}</div>;
  }

  return (
    <ul className="wp-tree-root" role="tree">
      {rootState.entries.map((entry) => (
        <TreeNode
          key={entry.name}
          entry={entry}
          parentPath=""
          depth={0}
          dirCache={dirCache}
          expanded={expanded}
          selectedPath={selectedPath}
          revealTarget={activeReveal}
          revealSeq={revealSeq}
          gitStatus={gitStatus}
          dirtyDirs={dirtyDirs}
          onSelectFile={selectFile}
          onToggleDir={toggleDir}
          onLoadMore={loadMore}
        />
      ))}
      {rootState.overflow ? (
        <li className="wp-tree-overflow">
          <button
            type="button"
            className="wp-tree-loadmore"
            disabled={rootState.loading}
            onClick={() => loadMore("", rootState.entries.length)}
          >
            Show {rootState.overflow} more
          </button>
        </li>
      ) : null}
    </ul>
  );
}

function TreeNode({
  entry,
  parentPath,
  depth,
  dirCache,
  expanded,
  selectedPath,
  revealTarget,
  revealSeq,
  gitStatus,
  dirtyDirs,
  onSelectFile,
  onToggleDir,
  onLoadMore,
}: {
  entry: WorkspaceTreeEntry;
  parentPath: string;
  depth: number;
  dirCache: ReadonlyMap<string, DirState>;
  expanded: ReadonlySet<string>;
  selectedPath: string | null;
  revealTarget: string | null;
  revealSeq?: number;
  gitStatus?: ReadonlyMap<string, WorkspaceGitFileStatus>;
  dirtyDirs?: ReadonlySet<string>;
  onSelectFile: (path: string) => void;
  onToggleDir: (dirPath: string) => void;
  onLoadMore: (dirPath: string, offset: number) => void;
}) {
  const fullPath = joinPath(parentPath, entry.name);
  const isDir = entry.kind === "dir";
  const isExpanded = expanded.has(fullPath);
  const dirState = isDir ? dirCache.get(fullPath) : undefined;
  const isSelected = !isDir && selectedPath === fullPath;
  const isRevealed = revealTarget != null && revealTarget === fullPath;
  const nodeRef = useRef<HTMLButtonElement>(null);
  const fileStatus = isDir ? undefined : gitStatus?.get(fullPath);
  const decoration = fileStatus ? gitBadge(fileStatus) : null;
  const isDirtyDir = isDir && (dirtyDirs?.has(fullPath) ?? false);

  // revealSeq is in the deps so a repeat reveal of the same (already-revealed)
  // node re-scrolls it into view even though `isRevealed` stays true.
  useEffect(() => {
    if (isRevealed) {
      nodeRef.current?.scrollIntoView({ block: "center" });
    }
  }, [isRevealed, revealSeq]);

  return (
    <li
      role="treeitem"
      aria-expanded={isDir ? isExpanded : undefined}
      aria-selected={isSelected}
      style={{ "--depth": depth } as CSSProperties}
    >
      <button
        ref={nodeRef}
        type="button"
        className={`wp-tree-node${isSelected || isRevealed ? " selected" : ""}${isDir ? " is-dir" : ""}${decoration ? ` git-${decoration.kind}` : ""}${isDirtyDir ? " git-dirty" : ""}`}
        onClick={() => {
          if (isDir) {
            onToggleDir(fullPath);
          } else {
            onSelectFile(fullPath);
          }
        }}
      >
        <span className="wp-tree-indent" style={{ width: `${depth * 16}px` }} />
        <span className="wp-tree-toggle" aria-hidden="true">
          {isDir ? (isExpanded ? "▾" : "▸") : ""}
        </span>
        <span className="wp-tree-icon" aria-hidden="true">
          {isDir ? <FolderIcon /> : <FileIcon />}
        </span>
        <span className="wp-tree-name">{entry.name}</span>
        {decoration ? (
          <span className={`wp-git-badge ${decoration.kind}`} aria-hidden="true">
            {decoration.letter}
          </span>
        ) : isDirtyDir ? (
          <span className="wp-git-dot" aria-hidden="true" />
        ) : null}
      </button>
      {isDir && isExpanded ? (
        <ul role="group">
          {dirState && dirState.entries.length > 0 ? (
            <>
              {dirState.entries.map((child) => (
                <TreeNode
                  key={child.name}
                  entry={child}
                  parentPath={fullPath}
                  depth={depth + 1}
                  dirCache={dirCache}
                  expanded={expanded}
                  selectedPath={selectedPath}
                  revealTarget={revealTarget}
                  revealSeq={revealSeq}
                  gitStatus={gitStatus}
                  dirtyDirs={dirtyDirs}
                  onSelectFile={onSelectFile}
                  onToggleDir={onToggleDir}
                  onLoadMore={onLoadMore}
                />
              ))}
              {dirState.overflow ? (
                <li
                  className="wp-tree-overflow"
                  style={{ "--depth": depth + 1 } as CSSProperties}
                >
                  <button
                    type="button"
                    className="wp-tree-loadmore"
                    disabled={dirState.loading}
                    onClick={() => onLoadMore(fullPath, dirState.entries.length)}
                  >
                    Show {dirState.overflow} more
                  </button>
                </li>
              ) : null}
            </>
          ) : dirState?.loading ? (
            <li
              className="wp-tree-loading-child"
              style={{ "--depth": depth + 1 } as CSSProperties}
            >
              Loading…
            </li>
          ) : dirState?.error ? (
            <li
              className="wp-tree-error-child"
              style={{ "--depth": depth + 1 } as CSSProperties}
            >
              {dirState.error}
            </li>
          ) : null}
        </ul>
      ) : null}
    </li>
  );
}
