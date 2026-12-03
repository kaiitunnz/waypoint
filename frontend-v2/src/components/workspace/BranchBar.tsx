"use client";

import { IconButton } from "@/components/ui/IconButton";
import { Cut } from "@/components/ui/Reveal";
import { Icon } from "@/components/ui/Icon";

import styles from "./BranchBar.module.css";
import { useWorkspace } from "./WorkspaceProvider";

export function BranchBar() {
  const { explorer } = useWorkspace();
  const { git } = explorer;
  const branch = git?.enabled && git.branch ? git : null;
  return (
    <div className={styles.bar}>
      {branch ? (
        <span className={styles.chip}>
          <Icon name="branch" size={15} />
          {branch.detached ? <span className={styles.detached}>detached</span> : null}
          <Cut text={branch.branch} mono className={styles.name} />
        </span>
      ) : null}
      <span className={styles.spacer} />
      <IconButton label="Refresh files" size="sm" onClick={explorer.refreshTree} spinning={explorer.treeRefreshing}>
        <Icon name="refresh" size={17} />
      </IconButton>
    </div>
  );
}
