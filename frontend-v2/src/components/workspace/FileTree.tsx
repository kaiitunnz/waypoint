"use client";

import { useEffect, useRef, useState, type CSSProperties } from "react";

import type { WorkspaceGitFileStatus } from "@waypoint/web-core/api";
import type { WorkspaceTree } from "@waypoint/web-core/hooks/useWorkspaceTree";
import { gitBadge } from "@waypoint/web-core/workspace/gitChanges";
import { joinPath, parentDir, type DirState } from "@waypoint/web-core/workspace/tree";

import { ActionChip } from "@/components/ui/ActionChip";
import { FileName } from "@/components/ui/FileName";
import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import styles from "./FileTree.module.css";
import { DirtyDot, GitBadge } from "./GitBadge";
import { useWorkspace } from "./WorkspaceProvider";

// The lazily loaded folder tree: git letters on changed files, a dot on folders holding changes, a
// capped folder's "Show N more", and each folder's own loading and failure. The row a request revealed
// scrolls into view once; a folder is marked only where the request was for the folder, since an open
// file's own row is its marker.
export function FileTree() {
  const { explorer, tree } = useWorkspace();
  // The reveal whose row has been scrolled to, so it scrolls once.
  const [consumed, setConsumed] = useState<number | null>(null);
  const root = tree.dirs.get("");
  const { openPath, revealDir, revealSeq } = explorer;
  const fileRevealed = openPath !== null && revealDir !== null && parentDir(openPath) === revealDir;
  const target = consumed === revealSeq ? null : fileRevealed ? openPath : tree.activeReveal;

  if (!root || (root.loading && root.entries.length === 0)) return <p className={styles.note}>Loading…</p>;
  if (root.error) {
    return (
      <div className={styles.failed}>
        <p className={styles.error}>{root.error}</p>
        <ActionChip icon="refresh" onClick={() => tree.reload("")}>
          Retry
        </ActionChip>
      </div>
    );
  }
  return (
    <ul className={styles.tree} role="tree" aria-label="Files">
      <Children
        dir=""
        state={root}
        depth={0}
        tree={tree}
        gitFileMap={explorer.gitFileMap}
        dirtyDirs={explorer.dirtyDirs}
        selectedPath={openPath}
        activeReveal={fileRevealed ? null : tree.activeReveal}
        target={target}
        onScrolled={() => setConsumed(revealSeq)}
        onSelect={(path) => {
          tree.clearReveal();
          void explorer.selectFile(path);
        }}
      />
    </ul>
  );
}

interface ChildrenProps {
  dir: string;
  state: DirState;
  depth: number;
  tree: WorkspaceTree;
  gitFileMap: ReadonlyMap<string, WorkspaceGitFileStatus>;
  dirtyDirs: ReadonlySet<string>;
  selectedPath: string | null;
  activeReveal: string | null;
  target: string | null;
  onScrolled: () => void;
  onSelect: (path: string) => void;
}

function Children({ dir, state, depth, tree, ...shared }: ChildrenProps) {
  const indent = { "--depth": depth } as CSSProperties;
  return (
    <>
      {state.entries.map((entry) => (
        <Node key={entry.name} path={joinPath(dir, entry.name)} isDir={entry.kind === "dir"} name={entry.name} depth={depth} tree={tree} {...shared} />
      ))}
      {state.overflow ? (
        <li className={styles.more} style={indent}>
          <ActionChip disabled={state.loading} onClick={() => tree.loadMore(dir, state.entries.length)}>
            Show {state.overflow} more
          </ActionChip>
        </li>
      ) : null}
    </>
  );
}

interface NodeProps extends Omit<ChildrenProps, "dir" | "state"> {
  path: string;
  name: string;
  isDir: boolean;
}

function Node({ path, name, isDir, depth, tree, gitFileMap, dirtyDirs, selectedPath, activeReveal, target, onScrolled, onSelect }: NodeProps) {
  const expanded = tree.expanded.has(path);
  const state = isDir ? tree.dirs.get(path) : undefined;
  const selected = !isDir && selectedPath === path;
  const revealed = activeReveal === path;
  const badge = isDir ? null : gitFileMap.has(path) ? gitBadge(gitFileMap.get(path)!) : null;
  const dirty = isDir && dirtyDirs.has(path);
  const row = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (target !== path) return;
    row.current?.scrollIntoView({ block: "center" });
    onScrolled();
  }, [target, path, onScrolled]);

  const indent = { "--depth": depth } as CSSProperties;
  return (
    <li role="treeitem" aria-expanded={isDir ? expanded : undefined} aria-selected={selected} style={indent}>
      <button
        ref={row}
        type="button"
        className={cx(styles.row, (selected || revealed) && styles.selected)}
        onClick={() => (isDir ? tree.toggleDir(path) : onSelect(path))}
      >
        <span className={styles.chevron} aria-hidden="true">
          {isDir ? <Icon name={expanded ? "chevron-down" : "chevron-right"} size={14} strokeWidth={2} /> : null}
        </span>
        <FileName name={name} className={styles.name} />
        {badge ? <GitBadge badge={badge} /> : dirty ? <DirtyDot /> : null}
      </button>
      {isDir && expanded ? (
        <ul role="group">
          {state && state.entries.length > 0 ? (
            <Children
              dir={path}
              state={state}
              depth={depth + 1}
              tree={tree}
              gitFileMap={gitFileMap}
              dirtyDirs={dirtyDirs}
              selectedPath={selectedPath}
              activeReveal={activeReveal}
              target={target}
              onScrolled={onScrolled}
              onSelect={onSelect}
            />
          ) : state?.loading ? (
            <li className={styles.child} style={{ "--depth": depth + 1 } as CSSProperties}>
              Loading…
            </li>
          ) : state?.error ? (
            <li className={cx(styles.child, styles.failed)} style={{ "--depth": depth + 1 } as CSSProperties}>
              <span className={styles.error}>{state.error}</span>
              <ActionChip icon="refresh" onClick={() => tree.reload(path)}>
                Retry
              </ActionChip>
            </li>
          ) : state ? (
            <li className={styles.child} style={{ "--depth": depth + 1 } as CSSProperties}>
              Empty
            </li>
          ) : null}
        </ul>
      ) : null}
    </li>
  );
}
