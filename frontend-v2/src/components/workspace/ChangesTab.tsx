"use client";

import { memo, useEffect } from "react";

import { useCopied } from "@waypoint/web-core/hooks/use-copied";
import { copyText } from "@waypoint/web-core/clipboard";
import { CHANGE_LETTER_LABEL } from "@waypoint/web-core/session/changesSummary";
import { gitBadge } from "@waypoint/web-core/workspace/gitChanges";
import { splitPath } from "@waypoint/web-core/workspacePaths";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { IconButton, IconLink } from "@/components/ui/IconButton";
import { cx } from "@/lib/cx";

import { ChangesColumn } from "./ChangesColumn";
import { DiffPanel } from "./DiffPanel";
import { SplitLayout } from "./ExplorerLayout";
import layout from "./ExplorerLayout.module.css";
import styles from "./ChangesTab.module.css";
import { useWorkspace } from "./WorkspaceProvider";

interface ChangesTabProps {
  // Opens the file in the Files tab, its folder revealed in the tree.
  onShowInFiles: (path: string) => void;
}

// The side pane's Changes tab: the changed files beside the selected file's diff.
export const ChangesTab = memo(function ChangesTab({ onShowInFiles }: ChangesTabProps) {
  const { explorer, changeSelection, watchChanges, changeDiff, diffLayout, setDiffLayout, changesPane: pane, setChangesPane: setPane, rawUrlFor } = useWorkspace();
  useEffect(watchChanges, [watchChanges]);
  const pathCopied = useCopied();
  const selected = changeSelection;
  const entry = selected ? explorer.gitFileMap.get(selected.path) : undefined;
  const badge = entry ? gitBadge(entry) : null;
  const kind = badge?.kind ?? null;
  const deleted = kind === "deleted";
  // Which kind of change this is, and which group's diff is showing.
  const facts =
    entry && badge && selected ? (
      <span title={entry.oldPath && entry.oldPath !== entry.path ? `${entry.oldPath} → ${entry.path}` : undefined}>
        {kind === "renamed" && entry.oldPath ? `Renamed from ${splitPath(entry.oldPath).base}` : CHANGE_LETTER_LABEL[badge.letter]} · {selected.staged ? "staged" : "unstaged"}
      </span>
    ) : null;

  const detail = selected ? (
    <div className={styles.detail}>
      <div className={styles.header}>
        <IconButton label="Back to changes" size="sm" className={styles.back} onClick={() => setPane("tree")}>
          <Icon name="chevron-left" size={20} />
        </IconButton>
        <div className={styles.path}>
          <PathLabel {...splitPath(selected.path)} full={selected.path} />
        </div>
        <div className={styles.actions}>
          <IconButton label="Copy path" size="sm" onClick={() => void copyText(selected.path).then((ok) => ok && pathCopied.markCopied())}>
            <Icon name={pathCopied.copied ? "check" : "link"} size={17} />
          </IconButton>
          {deleted ? null : (
            <>
              <IconButton label="Show in Files" size="sm" onClick={() => onShowInFiles(selected.path)}>
                <Icon name="files" size={17} />
              </IconButton>
              <IconLink label="Open raw" size="sm" href={rawUrlFor(selected.path)} target="_blank" rel="noreferrer">
                <Icon name="external" size={17} />
              </IconLink>
            </>
          )}
          <IconButton label="Refresh" size="sm" className={cx(explorer.treeRefreshing && styles.spinning)} onClick={explorer.refreshTree}>
            <Icon name="refresh" size={17} />
          </IconButton>
        </div>
      </div>
      <DiffPanel state={changeDiff} path={selected.path} lead={null} facts={facts} layout={diffLayout} onLayout={setDiffLayout} />
    </div>
  ) : (
    <div className={styles.detail}>
      <EmptyState title={explorer.changedCount > 0 ? "Select a file" : explorer.git ? "No changes" : explorer.gitSettled ? "Git status could not be read" : "Loading…"} />
    </div>
  );

  return <SplitLayout pane={pane} list={<ChangesColumn className={layout.tree} />} detail={detail} />;
});
