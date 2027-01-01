"use client";

import { useCallback, type ReactNode } from "react";

import { errorSentence } from "@waypoint/web-core/errors";
import { formatFileSize } from "@waypoint/web-core/attachments";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { editedAgo, markdownAssetPath, mtimeLabel } from "@waypoint/web-core/workspace/preview";

import { LoadFailed } from "@/components/ui/LoadFailed";
import { EmptyState } from "@/components/ui/EmptyState";
import { SegmentedControl } from "@/components/ui/SegmentedControl";

import { DiffPanel } from "./DiffPanel";
import { FileContent } from "./FileContent";
import { Toolbar } from "./Toolbar";
import styles from "./PreviewColumn.module.css";
import { PreviewHeader } from "./PreviewHeader";
import { useWorkspace } from "./WorkspaceProvider";

interface PreviewColumnProps {
  // Draws the path header; off where a surface draws its own.
  header?: boolean;
  onBack?: () => void;
}

export function PreviewColumn({ header = true, onBack }: PreviewColumnProps) {
  const { explorer, diffLayout, setDiffLayout, rawUrlFor } = useWorkspace();
  const { openPath, file, previewMode, gitFileMap } = explorer;
  const filePath = file.data?.path;
  // A Markdown file's own pictures come from the workspace.
  const assetSrc = useCallback(
    (src: string) => {
      const path = filePath === undefined ? null : markdownAssetPath(filePath, src);
      return path ? rawUrlFor(path) : undefined;
    },
    [filePath, rawUrlFor],
  );
  const changed = openPath !== null && gitFileMap.has(openPath);
  // A Diff stays switchable to Content after the file leaves git's list, such as after a commit.
  const switchable = changed || previewMode === "diff";
  const now = useServerNow();
  const facts: ReactNode = file.data ? (
    <span title={mtimeLabel(file.data.mtime)}>
      {formatFileSize(file.data.size)} · {editedAgo(file.data.mtime, now)}
    </span>
  ) : null;
  const lead: ReactNode = switchable ? (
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
  ) : null;

  if (!openPath) {
    return (
      <div className={styles.column}>
        <EmptyState title="No file open" />
      </div>
    );
  }
  return (
    <div className={styles.column}>
      {header ? <PreviewHeader onBack={onBack} /> : null}
      {previewMode === "diff" ? (
        <DiffPanel state={explorer.diff} path={openPath} lead={lead} facts={facts} layout={diffLayout} onLayout={setDiffLayout} onRetry={explorer.refreshTree} />
      ) : file.loading ? (
        <p className={styles.note}>Loading…</p>
      ) : file.error ? (
        <LoadFailed title="Couldn't read the file" detail={errorSentence(file.error, "Something went wrong")} onRetry={() => void explorer.selectFile(openPath)} />
      ) : file.data && explorer.rawUrl ? (
        <FileContent key={file.data.path} file={file.data} rawUrl={explorer.rawUrl} facts={facts} lead={lead} assetSrc={assetSrc} />
      ) : (
        <Toolbar>{lead}</Toolbar>
      )}
    </div>
  );
}
