import { filesSummary, formatFileSize, typeTag } from "@waypoint/web-core/attachments";
import type { PendingAttachment } from "@waypoint/web-core/hooks/useAttachments";
import type { Picture } from "@waypoint/web-core/pictures";

import { Button } from "@/components/ui/Button";
import { FileName } from "@/components/ui/FileName";
import { FileThumb } from "@/components/ui/FileThumb";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { useOpenPictures } from "@/components/viewer/PictureViewerProvider";
import { cx } from "@/lib/cx";

import { PictureTile } from "./PictureTile";

import styles from "./AttachmentTray.module.css";

interface AttachmentTrayProps {
  items: PendingAttachment[];
  onRemove: (localId: string) => void;
  onRetry: (localId: string) => void;
  onClear: () => void;
  // True while a send holds the files.
  locked: boolean;
}

// What the viewer shows of the tray: every picture in it, sent or not.
function trayPictures(items: PendingAttachment[]): Picture[] {
  return items.flatMap((item) =>
    item.isImage && item.previewUrl
      ? [
          {
            key: item.localId,
            name: item.name,
            url: item.previewUrl,
            previewUrl: item.previewUrl,
            thumbnailUrl: item.thumbnailUrl,
            width: item.spec?.width,
            height: item.spec?.height,
            file: item.file,
          },
        ]
      : [],
  );
}

export function AttachmentTray({ items, onRemove, onRetry, onClear, locked }: AttachmentTrayProps) {
  const open = useOpenPictures();
  const view = (localId: string) => {
    const pictures = trayPictures(items);
    open(pictures, pictures.findIndex((picture) => picture.key === localId));
  };
  return (
    <div className={styles.tray}>
      <div className={styles.head}>
        <span>{filesSummary(items)}</span>
        <Button variant="text" size="sm" disabled={locked} onClick={onClear}>
          Clear all
        </Button>
      </div>
      <ul className={styles.chips} aria-label="Attached files">
        {items.map((item) =>
          item.isImage ? (
            <PictureTile key={item.localId} item={item} onView={() => view(item.localId)} onRemove={onRemove} onRetry={onRetry} locked={locked} />
          ) : (
            <li
              key={item.localId}
              className={cx(styles.chip, item.status === "error" && styles.failed)}
              title={item.error ?? (item.referenced ? `${item.name} (linked)` : item.name)}
            >
              <FileThumb className={styles.thumb} src={null} />
              <span className={styles.text}>
                <FileName name={item.name} className={styles.name} />
                <span className={styles.meta}>
                  {item.status === "error"
                    ? "Upload failed"
                    : item.status === "uploading"
                      ? "Uploading…"
                      : `${item.referenced ? "↪ " : ""}${typeTag(item.name, false)}, ${formatFileSize(item.size)}`}
                </span>
              </span>
              {item.status === "error" ? (
                <IconButton label={`Retry ${item.name}`} size="sm" disabled={locked} onClick={() => onRetry(item.localId)}>
                  <Icon name="refresh" size={16} />
                </IconButton>
              ) : null}
              <IconButton label={`Remove ${item.name}`} size="sm" disabled={locked} onClick={() => onRemove(item.localId)}>
                <Icon name="close" size={16} />
              </IconButton>
            </li>
          ),
        )}
      </ul>
    </div>
  );
}
