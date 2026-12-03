"use client";

import { cx } from "@/lib/cx";

import styles from "./ExplorerLayout.module.css";
import { PreviewColumn } from "./PreviewColumn";
import { TreeColumn } from "./TreeColumn";
import { useWorkspace } from "./WorkspaceProvider";

interface ExplorerLayoutProps {
  // The tree and the preview always stack, one at a time, whatever the width.
  stacked?: boolean;
  // The preview carries its own header with the path and its actions.
  previewHeader?: boolean;
}

// The tree beside the preview. Below 700px of its own width they stack, one at a time, with a way
// back to the tree from the preview.
export function ExplorerLayout({ stacked, previewHeader = true }: ExplorerLayoutProps) {
  const { explorer } = useWorkspace();
  return (
    <div className={styles.explorer}>
      <div className={cx(styles.grid, stacked && styles.stacked)} data-pane={explorer.pane}>
        <TreeColumn className={styles.tree} />
        <PreviewColumn header={previewHeader} onBack={() => explorer.setPane("tree")} />
      </div>
    </div>
  );
}
