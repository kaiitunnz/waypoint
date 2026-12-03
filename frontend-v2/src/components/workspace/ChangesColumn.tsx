"use client";

import { BranchBar } from "./BranchBar";
import { ChangesList } from "./ChangesList";
import styles from "./ChangesColumn.module.css";
import { useWorkspace } from "./WorkspaceProvider";

interface ChangesColumnProps {
  className?: string;
}

// The Changes tab's list: the branch, then every changed file in its Staged and Unstaged group.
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
          <p className={styles.note}>{git === null ? (gitSettled ? "Git status could not be read" : "Loading…") : git.enabled ? "No changes" : "Git status is not available here"}</p>
        )}
      </div>
    </div>
  );
}
