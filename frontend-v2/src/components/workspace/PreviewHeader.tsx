"use client";

import { splitPath } from "@waypoint/web-core/workspacePaths";
import { useCopied } from "@waypoint/web-core/hooks/use-copied";

import { PathLabel } from "@/components/session/cards/PathLabel";
import { Icon } from "@/components/ui/Icon";
import { IconButton, IconLink } from "@/components/ui/IconButton";
import { cx } from "@/lib/cx";

import styles from "./PreviewHeader.module.css";
import { useWorkspace } from "./WorkspaceProvider";

interface PreviewHeaderProps {
  // Where the explorer stacks, the way back to the tree.
  onBack?: () => void;
}

// The open file's path with the actions on it, as icon buttons with tooltips.
export function PreviewHeader({ onBack }: PreviewHeaderProps) {
  const { explorer } = useWorkspace();
  const { openPath, rawUrl, file } = explorer;
  const pathCopied = useCopied();
  const contentCopied = useCopied();
  if (!openPath) return null;
  const copyPath = () => void explorer.copyPath().then((ok) => ok && pathCopied.markCopied());
  const copyContents = () => void explorer.copyContents().then((ok) => ok && contentCopied.markCopied());
  const hasContent = Boolean(file.data?.content);
  return (
    <div className={styles.header}>
      {onBack ? (
        <IconButton label="Back to files" size="sm" className={styles.back} onClick={onBack}>
          <Icon name="chevron-left" size={20} />
        </IconButton>
      ) : null}
      <div className={styles.path}>
        <PathLabel {...splitPath(openPath)} full={openPath} />
      </div>
      <div className={styles.actions}>
        <IconButton label="Copy path" size="sm" onClick={copyPath}>
          <Icon name={pathCopied.copied ? "check" : "link"} size={17} />
        </IconButton>
        <IconButton label="Copy contents" size="sm" disabled={!hasContent} onClick={copyContents}>
          <Icon name={contentCopied.copied ? "check" : "copy"} size={17} />
        </IconButton>
        {rawUrl && !file.error ? (
          <IconLink label="Open raw" size="sm" href={rawUrl} target="_blank" rel="noreferrer">
            <Icon name="external" size={17} />
          </IconLink>
        ) : null}
        <IconButton label="Refresh file" size="sm" className={cx(explorer.fileRefreshing && styles.spinning)} onClick={explorer.refreshPreview}>
          <Icon name="refresh" size={17} />
        </IconButton>
      </div>
    </div>
  );
}
