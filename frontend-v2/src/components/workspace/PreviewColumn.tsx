"use client";

import { useMemo, type ReactNode } from "react";

import { formatFileSize } from "@waypoint/web-core/attachments";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { editedAgo, mtimeLabel } from "@waypoint/web-core/workspace/preview";

import { EmptyState } from "@/components/ui/EmptyState";
import { SegmentedControl } from "@/components/ui/SegmentedControl";

import { DiffPanel } from "./DiffPanel";
import { FileContent } from "./FileContent";
import { Toolbar } from "./Toolbar";
import styles from "./PreviewColumn.module.css";
import { PreviewHeader } from "./PreviewHeader";
import { useWorkspace } from "./WorkspaceProvider";

interface PreviewColumnProps {
  // The header with the path and its actions; a surface with a header of its own turns it off.
  header?: boolean;
  onBack?: () => void;
}

// The explorer's right column: the open file as Content or, for a changed file, its Diff.
export function PreviewColumn({ header = true, onBack }: PreviewColumnProps) {
  const { explorer, diffLayout, setDiffLayout } = useWorkspace();
  const { openPath, file, previewMode, gitFileMap } = explorer;
  const changed = openPath !== null && gitFileMap.has(openPath);
  // A Diff stays switchable to Content after the file leaves git's list, such as after a commit.
  const switchable = changed || previewMode === "diff";
  const now = useServerNow();
  // Size and when the file was edited, once it has been read.
  const facts: ReactNode = file.data ? (
    <span title={mtimeLabel(file.data.mtime)}>
      {formatFileSize(file.data.size)} · {editedAgo(file.data.mtime, now)}
    </span>
  ) : null;
  const lead = useMemo<ReactNode>(
    () =>
      switchable ? (
        <SegmentedControl
          label="View"
          size="sm"
          value={previewMode}
          onChange={explorer.setPreviewMode}
          segments={[
            { value: "content", label: "Content" },
            { value: "diff", label: "Diff" },
          ]}
        />
      ) : null,
    [switchable, previewMode, explorer.setPreviewMode],
  );

  if (!openPath) {
    return (
      <div className={styles.column}>
        <EmptyState title="Select a file" />
      </div>
    );
  }
  return (
    <div className={styles.column}>
      {header ? <PreviewHeader onBack={onBack} /> : null}
      {previewMode === "diff" ? (
        <DiffPanel state={explorer.diff} path={openPath} lead={lead} facts={facts} layout={diffLayout} onLayout={setDiffLayout} />
      ) : file.loading ? (
        <p className={styles.note}>Loading…</p>
      ) : file.error ? (
        <p className={styles.error}>{file.error}</p>
      ) : file.data && explorer.rawUrl ? (
        <FileContent key={file.data.path} file={file.data} rawUrl={explorer.rawUrl} facts={facts} lead={lead} />
      ) : (
        <Toolbar>{lead}</Toolbar>
      )}
    </div>
  );
}
