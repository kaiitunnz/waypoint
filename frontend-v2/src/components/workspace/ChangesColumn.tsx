"use client";

import { BranchBar } from "./BranchBar";
import { ChangesList } from "./ChangesList";
import styles from "./ChangesColumn.module.css";
import { useWorkspace } from "./WorkspaceProvider";

interface ChangesColumnProps {
  onOpen: () => void;
  className?: string;
}

// The Changes tab's list: the branch, then every changed file in its Staged and Unstaged group.
export function ChangesColumn({ onOpen, className }: ChangesColumnProps) {
  const { explorer, changeSelection, selectChange } = useWorkspace();
  const { git, changedCount, changes } = explorer;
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
            onOpen={(file, staged) => {
              selectChange(file, staged);
              onOpen();
            }}
          />
        ) : (
          <p className={styles.note}>{git === null ? "Loading…" : git.enabled ? "No changes" : "Git status is not available here"}</p>
        )}
      </div>
    </div>
  );
}
