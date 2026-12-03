"use client";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import { BranchBar } from "./BranchBar";
import { ChangesList } from "./ChangesList";
import { FileTree } from "./FileTree";
import { FindResults, GoToFileField } from "./GoToFile";
import styles from "./TreeColumn.module.css";
import { useWorkspace } from "./WorkspaceProvider";

const CHANGES_ROWS = 8;

// The explorer's left column: Go to file, the branch, the collapsible Changes group, then the tree.
export function TreeColumn({ className }: { className?: string }) {
  const { explorer, tree } = useWorkspace();
  const { changes, changedCount } = explorer;
  return (
    <div className={cx(styles.column, className)}>
      <div className={styles.top}>
        <GoToFileField />
        <BranchBar />
      </div>
      <div className={styles.scroll}>
        {explorer.filtering ? (
          <FindResults />
        ) : (
          <>
            {changedCount > 0 ? (
              <section className={styles.changes} aria-label="Changes">
                <button type="button" className={styles.heading} aria-expanded={!explorer.changesCollapsed} onClick={explorer.toggleChanges}>
                  <Icon name={explorer.changesCollapsed ? "chevron-right" : "chevron-down"} size={14} strokeWidth={2} />
                  Changes
                  <span className={styles.count}>{changedCount}</span>
                </button>
                {explorer.changesCollapsed ? null : (
                  <ChangesList
                    groups={changes}
                    limit={CHANGES_ROWS}
                    isSelected={(file, staged) => explorer.previewMode === "diff" && explorer.openPath === file.path && explorer.diffStaged === staged}
                    onOpen={(file, staged) => {
                      tree.clearReveal();
                      explorer.openFromChanges(file, staged);
                    }}
                  />
                )}
              </section>
            ) : null}
            <h3 className={styles.files}>Files</h3>
            <FileTree />
          </>
        )}
      </div>
    </div>
  );
}
