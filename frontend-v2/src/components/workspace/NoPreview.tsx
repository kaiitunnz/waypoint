import { formatFileSize } from "@waypoint/web-core/attachments";

import { ActionLink } from "@/components/ui/ActionChip";

import styles from "./NoPreview.module.css";

interface NoPreviewProps {
  label: string;
  size: number;
  rawUrl: string;
}

// A file with nothing to draw: a binary file, one too large to read here, or an image that did not load.
export function NoPreview({ label, size, rawUrl }: NoPreviewProps) {
  return (
    <div className={styles.none}>
      <p className={styles.label}>{label}</p>
      <p className={styles.size}>{formatFileSize(size)}</p>
      <ActionLink icon="external" href={rawUrl} target="_blank" rel="noreferrer">
        Open raw
      </ActionLink>
    </div>
  );
}
