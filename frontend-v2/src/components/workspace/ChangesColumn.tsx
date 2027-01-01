"use client";

import { changesStatus, CHANGES_STATUS_LABEL } from "@waypoint/web-core/workspace/gitChanges";

import { LoadFailed } from "@/components/ui/LoadFailed";

import { BranchBar } from "./BranchBar";
import { ChangesList } from "./ChangesList";
import styles from "./ChangesColumn.module.css";
import { useWorkspace } from "./WorkspaceProvider";

interface ChangesColumnProps {
  className?: string;
}

export function ChangesColumn({ className }: ChangesColumnProps) {
  const { explorer, changeSelection, selectChange } = useWorkspace();
  const { git, gitSettled, changedCount, changes } = explorer;
  return (
    <div className={`${styles.column} ${className ?? ""}`}>
      <div className={styles.top}>
        <BranchBar />
      </div>
      <div className={styles.scroll}>
        {changedCount > 0 ? (
          <ChangesList
            groups={changes}
            labels="always"
            sticky
            isSelected={(file, staged) => changeSelection?.path === file.path && changeSelection.staged === staged}
            onOpen={selectChange}
          />
        ) : (
          changesStatus(git, gitSettled) === "unreadable" ? (
            <LoadFailed line className={styles.note} title={`${CHANGES_STATUS_LABEL.unreadable}.`} onRetry={explorer.refreshTree} />
          ) : (
            <p className={styles.note}>{CHANGES_STATUS_LABEL[changesStatus(git, gitSettled)]}</p>
          )
        )}
      </div>
    </div>
  );
}
