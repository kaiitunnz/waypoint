"use client";

import { IconButton } from "@/components/ui/IconButton";
import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import styles from "./BranchBar.module.css";
import { useWorkspace } from "./WorkspaceProvider";

// The branch chip (a detached HEAD says so) and the refresh that reads the tree and git again.
export function BranchBar() {
  const { explorer } = useWorkspace();
  const { git } = explorer;
  const branch = git?.enabled && git.branch ? git : null;
  return (
    <div className={styles.bar}>
      {branch ? (
        <span className={styles.chip} title={branch.detached ? `Detached HEAD at ${branch.branch}` : `On branch ${branch.branch}`}>
          <Icon name="branch" size={15} />
          {branch.detached ? <span className={styles.detached}>detached</span> : null}
          <span className={styles.name}>{branch.branch}</span>
        </span>
      ) : null}
      <span className={styles.spacer} />
      <IconButton label="Refresh files" size="sm" onClick={explorer.refreshTree} className={cx(explorer.treeRefreshing && styles.spinning)}>
        <Icon name="refresh" size={17} />
      </IconButton>
    </div>
  );
}
