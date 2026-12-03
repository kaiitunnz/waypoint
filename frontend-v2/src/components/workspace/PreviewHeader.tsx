"use client";

import { useCopied } from "@waypoint/web-core/hooks/use-copied";

import { Icon } from "@/components/ui/Icon";
import { IconButton, IconLink } from "@/components/ui/IconButton";

import { ExplorerHeader } from "./ExplorerHeader";
import { useWorkspace } from "./WorkspaceProvider";

interface PreviewHeaderProps {
  // Where the explorer stacks, the way back to the tree.
  onBack?: () => void;
}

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
    <ExplorerHeader path={openPath} back={onBack ? { label: "Back to files", onClick: onBack } : undefined}>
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
      <IconButton label="Refresh file" size="sm" spinning={explorer.fileRefreshing} onClick={explorer.refreshPreview}>
        <Icon name="refresh" size={17} />
      </IconButton>
    </ExplorerHeader>
  );
}
