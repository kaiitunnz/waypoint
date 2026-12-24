"use client";

import Link from "next/link";
import { type ReactNode, useId, useRef } from "react";

import {
  type WorkspaceFindMatch,
  type WorkspaceGitFileStatus,
} from "@waypoint/web-core/api";
import { formatFileSize } from "@waypoint/web-core/attachments";
import { FileIcon } from "@/components/AttachmentTray";
import { FilePreview } from "@/components/FilePreview";
import { WorkspaceDiff } from "@/components/WorkspaceDiff";
import { WorkspaceTree } from "@/components/WorkspaceTree";
import { useBelowView } from "@waypoint/web-core/hooks/useBelowView";
import { useScrollToMoved } from "@waypoint/web-core/hooks/useScrollToMoved";
import { useWorkspaceExplorer } from "@waypoint/web-core/hooks/useWorkspaceExplorer";
import type { WorkspaceFind } from "@waypoint/web-core/hooks/useWorkspaceFind";
import { ignoredNote, subsequenceRuns } from "@waypoint/web-core/workspace/find";
import { gitBadge, splitDir } from "@waypoint/web-core/workspace/gitChanges";

function GitChangeGroup({
  label,
  files,
  staged,
  openPath,
  active,
  showLabel,
  onOpen,
}: {
  label: string;
  files: readonly WorkspaceGitFileStatus[];
  staged: boolean;
  openPath: string | null;
  active: boolean;
  showLabel: boolean;
  onOpen: (status: WorkspaceGitFileStatus, staged: boolean) => void;
}) {
  return (
    <div className="wp-changes-group">
      {showLabel ? (
        <p className="wp-changes-label">
          {label}
          <span className="wp-changes-count">{files.length}</span>
        </p>
      ) : null}
      <ul className="wp-changes-list">
        {files.map((file) => {
          const { letter, kind } = gitBadge(file);
          const selected = active && openPath === file.path;
          const { name, dir } = splitDir(file.path);
          return (
            <li key={file.path}>
              <button
                type="button"
                className={`wp-changes-item${selected ? " selected" : ""}`}
                title={file.path}
                onClick={() => onOpen(file, staged)}
              >
                <span className={`wp-git-badge ${kind}`} aria-hidden="true">
                  {letter}
                </span>
                <span className="wp-changes-name">{name}</span>
                {dir ? <span className="wp-changes-dir">{dir}</span> : null}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

// Bold the characters of `query` that matched within `text` so finder results
// show which ones did. Non-matching spans render plain.
function highlightMatch(text: string, query: string): ReactNode {
  return subsequenceRuns(text, query).map((run, i) =>
    run.hit ? (
      <mark key={i} className="wp-find-hl">
        {run.text}
      </mark>
    ) : (
      run.text
    ),
  );
}

function WorkspaceFindResults({
  find,
  query,
  gitFileMap,
  onPick,
}: {
  find: WorkspaceFind;
  query: string;
  gitFileMap: ReadonlyMap<string, WorkspaceGitFileStatus>;
  onPick: (path: string) => void;
}) {
  const list = useScrollToMoved<HTMLDivElement>(find.moveSeq);
  const headingId = useId();
  const groupTop = useRef<HTMLDivElement>(null);
  const [groupFoot, pinned] = useBelowView<HTMLDivElement>();
  if (find.status === "error")
    return <div className="wp-find-status error">{find.error}</div>;
  if (find.status === "searching")
    return <div className="wp-find-status">Searching…</div>;
  const { matches, ignored } = find;
  const note = ignored
    ? ignoredNote(ignored, "More matches — refine the search.")
    : null;
  const row = (match: WorkspaceFindMatch, index: number) => {
    const { name, dir } = splitDir(match.path);
    const status = gitFileMap.get(match.path);
    const badge = status ? gitBadge(status) : null;
    return (
      <li key={match.path} role="option" aria-selected={index === find.active}>
        <button
          type="button"
          className={`wp-find-item${index === find.active ? " active" : ""}`}
          title={match.path}
          onClick={() => onPick(match.path)}
        >
          <span className="wp-find-icon" aria-hidden="true">
            <FileIcon />
          </span>
          <span className="wp-find-name">{highlightMatch(name, query)}</span>
          {dir ? <span className="wp-find-dir">{dir}</span> : null}
          {badge ? (
            <span className={`wp-git-badge ${badge.kind}`} aria-hidden="true">
              {badge.letter}
            </span>
          ) : null}
        </button>
      </li>
    );
  };
  return (
    <div ref={list}>
      {find.status === "empty" ? (
        <div className="wp-find-status">No files match “{query}”.</div>
      ) : null}
      {matches.length > 0 ? (
        <ul
          className="wp-find-list"
          role="listbox"
          aria-label="File search results"
        >
          {matches.map(row)}
          {find.truncated ? (
            <li className="wp-find-more">More matches — refine the search.</li>
          ) : null}
        </ul>
      ) : null}
      {ignored ? (
        <>
          <div ref={groupTop} />
          {/* A sibling of the lists, so that it can stick anywhere over them. */}
          <button
            type="button"
            id={headingId}
            className={`wp-find-group${pinned ? " pinned" : ""}`}
            tabIndex={pinned ? 0 : -1}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() =>
              pinned && groupTop.current?.scrollIntoView({ block: "start" })
            }
          >
            <span>Ignored</span>
            {ignored.matches.length > 0 ? (
              <span className="wp-changes-total">{ignored.matches.length}</span>
            ) : null}
            {pinned ? (
              <span className="wp-find-group-go" aria-hidden="true">
                ▾
              </span>
            ) : null}
          </button>
          <div ref={groupFoot} />
          <ul
            className="wp-find-list"
            role="listbox"
            aria-labelledby={headingId}
          >
            {ignored.matches.map((match, index) =>
              row(match, matches.length + index),
            )}
            {note ? <li className="wp-find-more">{note}</li> : null}
          </ul>
        </>
      ) : null}
    </div>
  );
}

interface WorkspaceExplorerProps {
  host: string;
  token: string;
  sessionId: string;
  initialPath?: string;
  initialDir?: string;
  revealSeq?: number;
  headerActions?: ReactNode;
  showFullPageLink?: boolean;
  // When false (e.g. the dock is closed but kept mounted to preserve state),
  // the focus auto-refresh is suspended.
  active?: boolean;
}

export function WorkspaceExplorer({
  host,
  token,
  sessionId,
  initialPath,
  initialDir,
  revealSeq,
  headerActions,
  showFullPageLink = false,
  active = true,
}: WorkspaceExplorerProps) {
  const explorer = useWorkspaceExplorer({
    host,
    token,
    sessionId,
    active,
    initialPath,
    initialDir,
    revealSeq,
  });
  const {
    root,
    git: gitStatus,
    gitFileMap,
    dirtyDirs,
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
    rawUrl,
    mtime,
    pane,
    setPane,
    selectFile,
    openFromChanges,
    onRootLoaded,
    revealDir,
    revealSeq: treeRevealSeq,
    treeRefreshSeq,
    refreshTree,
    refreshFile,
    treeRefreshing,
    fileRefreshing,
    copyPath,
    copyContents,
  } = explorer;
  const fullPageHref = showFullPageLink ? explorer.fullPageHref : null;

  return (
    <div className="wp-explorer">
      <div className="wp-panel-header">
        <div className="wp-panel-title">
          <span>Workspace files</span>
          {root ? (
            <span className="wp-panel-cwd" title={root.worktreePath ?? root.cwd}>
              {root.worktreePath ?? root.cwd}
            </span>
          ) : null}
        </div>
        <div className="wp-panel-mobile-toggle">
          <button
            type="button"
            className={`wp-toggle-btn${pane === "tree" ? " active" : ""}`}
            onClick={() => setPane("tree")}
          >
            Tree
          </button>
          <button
            type="button"
            className={`wp-toggle-btn${pane === "preview" ? " active" : ""}`}
            onClick={() => setPane("preview")}
          >
            Preview
          </button>
        </div>
        {fullPageHref ? (
          <Link
            href={fullPageHref}
            target="_blank"
            rel="noreferrer"
            className="wp-panel-fullpage-link"
          >
            Open in full page ↗
          </Link>
        ) : null}
        {headerActions}
      </div>

      <div className="wp-panel-body">
        <div className={`wp-tree-pane${pane === "preview" ? " wp-mobile-hidden" : ""}`}>
          <div className="wp-tree-toolbar">
            <span className="wp-tree-toolbar-label">Files</span>
            {gitStatus?.enabled && gitStatus.branch ? (
              <span
                className={`wp-branch${gitStatus.detached ? " detached" : ""}`}
                title={
                  gitStatus.detached
                    ? `Detached HEAD at ${gitStatus.branch}`
                    : `On branch ${gitStatus.branch}`
                }
              >
                <span className="wp-branch-icon" aria-hidden="true">
                  {gitStatus.detached ? "➤" : "⎇"}
                </span>
                <span className="wp-branch-name">{gitStatus.branch}</span>
              </span>
            ) : null}
            <button
              type="button"
              className={`wp-refresh-btn${treeRefreshing ? " spinning" : ""}`}
              onClick={refreshTree}
              title="Refresh files"
              aria-label="Refresh files"
            >
              <span className="wp-refresh-icon" aria-hidden="true">⟳</span>
            </button>
          </div>
          <div className={`wp-tree-filter${filtering ? " active" : ""}`}>
            <svg
              className="wp-tree-filter-icon"
              viewBox="0 0 16 16"
              width="13"
              height="13"
              aria-hidden="true"
            >
              <circle
                cx="6.5"
                cy="6.5"
                r="4.5"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.4"
              />
              <line
                x1="10"
                y1="10"
                x2="14"
                y2="14"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinecap="round"
              />
            </svg>
            <input
              className="wp-tree-filter-input"
              type="text"
              placeholder="Go to file…"
              value={filterQuery}
              onChange={(e) => setFilterQuery(e.target.value)}
              onKeyDown={onFilterKey}
              aria-label="Filter files"
              spellCheck={false}
              autoComplete="off"
            />
            {filterQuery ? (
              <button
                type="button"
                className="wp-tree-filter-clear"
                onClick={() => setFilterQuery("")}
                aria-label="Clear filter"
              >
                ×
              </button>
            ) : null}
          </div>
          {filtering ? (
            <div className="wp-tree-scroll">
              <WorkspaceFindResults
                find={find}
                query={filterQuery.trim()}
                gitFileMap={gitFileMap}
                onPick={pickFindResult}
              />
            </div>
          ) : (
            <>
          {changes.staged.length > 0 || changes.unstaged.length > 0 ? (
            <div className={`wp-changes${changesCollapsed ? " collapsed" : ""}`}>
              <button
                type="button"
                className="wp-changes-header"
                onClick={toggleChanges}
                aria-expanded={!changesCollapsed}
              >
                <span className="wp-changes-chevron" aria-hidden="true">
                  {changesCollapsed ? "▸" : "▾"}
                </span>
                <span>Changes</span>
                <span className="wp-changes-total">{changedCount}</span>
              </button>
              {!changesCollapsed ? (
                <div className="wp-changes-groups">
                  {changes.staged.length > 0 ? (
                    <GitChangeGroup
                      label="Staged"
                      files={changes.staged}
                      staged
                      openPath={openPath}
                      active={previewMode === "diff" && diffStaged}
                      showLabel={changes.showLabels}
                      onOpen={openFromChanges}
                    />
                  ) : null}
                  {changes.unstaged.length > 0 ? (
                    <GitChangeGroup
                      label="Unstaged"
                      files={changes.unstaged}
                      staged={false}
                      openPath={openPath}
                      active={previewMode === "diff" && !diffStaged}
                      showLabel={changes.showLabels}
                      onOpen={openFromChanges}
                    />
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
          <div className="wp-tree-scroll">
            <WorkspaceTree
              host={host}
              token={token}
              sessionId={sessionId}
              selectedPath={openPath}
              revealPath={revealDir}
              revealSeq={treeRevealSeq}
              refreshSeq={treeRefreshSeq}
              gitStatus={gitFileMap}
              dirtyDirs={dirtyDirs}
              onSelectFile={selectFile}
              onRootLoaded={onRootLoaded}
            />
          </div>
            </>
          )}
        </div>

        <div className={`wp-preview-pane${pane === "tree" ? " wp-mobile-hidden" : ""}`}>
          {openPath ? (
            <>
              <div className="wp-preview-header">
                <span className="wp-preview-path" title={openPath}>
                  {openPath}
                </span>
                <div className="wp-preview-actions">
                  {gitFileMap.has(openPath) ? (
                    <div className="wp-preview-modetoggle">
                      <button
                        type="button"
                        className={`wp-mode-btn${previewMode === "content" ? " active" : ""}`}
                        onClick={() => setPreviewMode("content")}
                      >
                        Content
                      </button>
                      <button
                        type="button"
                        className={`wp-mode-btn${previewMode === "diff" ? " active" : ""}`}
                        onClick={() => setPreviewMode("diff")}
                      >
                        Diff
                      </button>
                    </div>
                  ) : null}
                  {previewMode === "content" && file.data ? (
                    <span className="wp-preview-meta">
                      {formatFileSize(file.data.size)} · {mtime}
                    </span>
                  ) : null}
                  <button
                    type="button"
                    className={`wp-preview-btn wp-refresh-btn${file.loading || fileRefreshing ? " spinning" : ""}`}
                    onClick={refreshFile}
                    title="Refresh file"
                    aria-label="Refresh file"
                  >
                    <span className="wp-refresh-icon" aria-hidden="true">⟳</span>
                  </button>
                  <button
                    type="button"
                    className="wp-preview-btn"
                    onClick={() => void copyPath()}
                    title="Copy path"
                  >
                    Copy path
                  </button>
                  {previewMode === "content" && file.data?.content ? (
                    <button
                      type="button"
                      className="wp-preview-btn"
                      onClick={() => void copyContents()}
                      title="Copy contents"
                    >
                      Copy contents
                    </button>
                  ) : null}
                  {previewMode === "content" && rawUrl ? (
                    <a
                      href={rawUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="wp-preview-btn"
                      title="Open raw"
                    >
                      Open raw ↗
                    </a>
                  ) : null}
                </div>
              </div>
              <div className="wp-preview-body">
                {previewMode === "diff" ? (
                  diff.loading ? (
                    <div className="wp-preview-loading">Loading…</div>
                  ) : diff.error ? (
                    <div className="wp-preview-error">{diff.error}</div>
                  ) : diff.data && diff.data.files.length > 0 ? (
                    <WorkspaceDiff preview={diff.data} path={openPath} />
                  ) : (
                    <div className="wp-preview-empty">No changes against HEAD</div>
                  )
                ) : file.loading ? (
                  <div className="wp-preview-loading">Loading…</div>
                ) : file.error ? (
                  <div className="wp-preview-error">{file.error}</div>
                ) : file.data ? (
                  <FilePreview
                    key={file.data.path}
                    file={file.data}
                    rawUrl={rawUrl ?? ""}
                  />
                ) : null}
              </div>
            </>
          ) : (
            <div className="wp-preview-empty">Select a file to preview</div>
          )}
        </div>
      </div>
    </div>
  );
}
