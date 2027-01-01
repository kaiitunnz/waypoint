"use client";

import { memo, useEffect } from "react";

import { useCopied } from "@waypoint/web-core/hooks/use-copied";
import { copyText } from "@waypoint/web-core/clipboard";
import { changeFacts, changesStatus, CHANGES_STATUS_LABEL, gitBadge, renameTitle } from "@waypoint/web-core/workspace/gitChanges";

import { LoadFailed } from "@/components/ui/LoadFailed";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { IconButton, IconLink } from "@/components/ui/IconButton";

import { ChangesColumn } from "./ChangesColumn";
import { DiffPanel } from "./DiffPanel";
import { ExplorerHeader } from "./ExplorerHeader";
import { SplitLayout } from "./ExplorerLayout";
import layout from "./ExplorerLayout.module.css";
import styles from "./ChangesTab.module.css";
import { useShown } from "./Shown";
import { useWorkspace } from "./WorkspaceProvider";

interface ChangesTabProps {
  onShowInFiles: (path: string) => void;
}

export const ChangesTab = memo(function ChangesTab({ onShowInFiles }: ChangesTabProps) {
  const { explorer, changeSelection: selected, watchChanges, changeDiff, diffLayout, setDiffLayout, changesPane: pane, setChangesPane: setPane, rawUrlFor } = useWorkspace();
  const shown = useShown();
  useEffect(() => {
    watchChanges(shown);
    return () => watchChanges(false);
  }, [watchChanges, shown]);
  const pathCopied = useCopied();
  const entry = selected ? explorer.gitFileMap.get(selected.path) : undefined;
  const deleted = entry !== undefined && gitBadge(entry).kind === "deleted";
  const facts =
    entry && selected ? <span title={renameTitle(entry)}>{changeFacts(entry, selected.staged)}</span> : null;

  const detail = selected ? (
    <div className={styles.detail}>
      <ExplorerHeader path={selected.path} back={{ label: "Back to changes", onClick: () => setPane("tree") }}>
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
        <IconButton label="Refresh" size="sm" spinning={explorer.treeRefreshing} onClick={explorer.refreshTree}>
          <Icon name="refresh" size={17} />
        </IconButton>
      </ExplorerHeader>
      <DiffPanel state={changeDiff} path={selected.path} lead={null} facts={facts} layout={diffLayout} onLayout={setDiffLayout} onRetry={explorer.refreshTree} />
    </div>
  ) : (
    <div className={styles.detail}>
      {explorer.changedCount === 0 && changesStatus(explorer.git, explorer.gitSettled) === "unreadable" ? (
        <LoadFailed title={CHANGES_STATUS_LABEL.unreadable} onRetry={explorer.refreshTree} />
      ) : (
        <EmptyState title={explorer.changedCount > 0 ? "No file open" : CHANGES_STATUS_LABEL[changesStatus(explorer.git, explorer.gitSettled)]} />
      )}
    </div>
  );

  return <SplitLayout pane={pane} list={<ChangesColumn className={layout.tree} />} detail={detail} />;
});
