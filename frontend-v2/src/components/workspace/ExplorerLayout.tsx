"use client";

import type { ReactNode } from "react";

import { cx } from "@/lib/cx";

import styles from "./ExplorerLayout.module.css";
import { PreviewColumn } from "./PreviewColumn";
import { TreeColumn } from "./TreeColumn";
import { useWorkspace } from "./WorkspaceProvider";

interface SplitLayoutProps {
  // Which of the two shows where they stack.
  pane: "tree" | "preview";
  list: ReactNode;
  detail: ReactNode;
  // They always stack, one at a time, whatever the width.
  stacked?: boolean;
}

// A list beside its detail. Below 700px of its own width they stack, one at a time, the detail
// carrying a way back to the list.
export function SplitLayout({ pane, list, detail, stacked }: SplitLayoutProps) {
  return (
    <div className={styles.explorer}>
      <div className={cx(styles.grid, stacked && styles.stacked)} data-pane={pane}>
        {list}
        {detail}
      </div>
    </div>
  );
}

interface ExplorerLayoutProps {
  stacked?: boolean;
  // The preview carries its own header with the path and its actions.
  previewHeader?: boolean;
}

// The tree beside the preview.
export function ExplorerLayout({ stacked, previewHeader = true }: ExplorerLayoutProps) {
  const { explorer } = useWorkspace();
  return (
    <SplitLayout
      pane={explorer.pane}
      stacked={stacked}
      list={<TreeColumn className={styles.tree} />}
      detail={<PreviewColumn header={previewHeader} onBack={() => explorer.setPane("tree")} />}
    />
  );
}
