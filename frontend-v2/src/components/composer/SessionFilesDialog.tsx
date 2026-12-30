"use client";

import { useRef, type AnchorHTMLAttributes, type MouseEvent } from "react";

import { attachmentUrl } from "@waypoint/web-core/api";
import { filesSummary, formatFileSize, opensAsText, typeTag } from "@waypoint/web-core/attachments";
import { useSessionFiles } from "@waypoint/web-core/hooks/useSessionFiles";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { attachmentPictures } from "@waypoint/web-core/pictures";
import type { SessionAttachment } from "@waypoint/web-core/types";
import { formatRelativeTime } from "@waypoint/web-core/usage";

import { useTextFileLink } from "@/components/files/TextFileProvider";
import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog } from "@/components/ui/Dialog";
import { FileName } from "@/components/ui/FileName";
import { FileThumb } from "@/components/ui/FileThumb";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { useToast } from "@/components/ui/Toast";
import { pictureTriggerProps, useOpenPictures } from "@/components/viewer/PictureViewerProvider";

import styles from "./SessionFilesDialog.module.css";

interface SessionFilesDialogProps {
  host: string;
  token: string;
  sessionId: string;
  open: boolean;
  onClose: () => void;
  // Adds a stored file to the draft without uploading it again.
  onReference: (file: SessionAttachment) => void;
  referencedIds: ReadonlySet<string>;
  // The server no longer has these files.
  onDeleted: (ids: string[]) => void;
  // True while a send may still need a file.
  locked: boolean;
}

export function SessionFilesDialog({
  host,
  token,
  sessionId,
  open,
  onClose,
  onReference,
  referencedIds,
  onDeleted,
  locked,
}: SessionFilesDialogProps) {
  const { items, error, confirmingClear, setConfirmingClear, busy, remove, clearAll } = useSessionFiles(
    host,
    token,
    sessionId,
    open,
  );

  const { toast } = useToast();
  const textLink = useTextFileLink();
  const openPictures = useOpenPictures();
  const pictures = attachmentPictures(items ?? [], host, token, sessionId);
  const content = useRef<HTMLDivElement>(null);
  // A control about to go or be disabled hands its focus to a row's link, or to
  // the list when no row is left.
  function keepFocus(row: Element | null | undefined) {
    (row?.querySelector("a") ?? content.current)?.focus();
  }

  async function removeFile(id: string, filename: string) {
    if (await remove(id)) onDeleted([id]);
    // The hook reloads the list, which brings the row back.
    else toast({ message: `Failed to delete ${filename}`, tone: "error" });
  }
  async function removeAll() {
    const ids = (items ?? []).map((file) => file.id);
    if (await clearAll()) {
      keepFocus(null);
      onDeleted(ids);
    }
  }

  // What a plain click on a file's thumbnail and name does; null where the row offers nothing of its own.
  function viewLink(file: SessionAttachment): AnchorHTMLAttributes<HTMLAnchorElement> | null {
    const at = pictures.findIndex((picture) => picture.key === file.id);
    if (at >= 0) {
      return {
        "aria-haspopup": "dialog",
        ...pictureTriggerProps,
        onClick: (event: MouseEvent) => {
          if (!isPlainPrimaryClick(event)) return;
          event.preventDefault();
          openPictures(pictures, at);
        },
      };
    }
    return opensAsText(file.filename) ? textLink({ host, token, sessionId, attachmentId: file.id, name: file.filename }) : null;
  }

  const footer =
    items && items.length > 0 ? (
      <Button variant="danger" busy={busy} disabled={locked} onClick={() => setConfirmingClear(true)}>
        {busy ? "Deleting…" : "Delete all"}
      </Button>
    ) : undefined;

  return (
    <>
      <Dialog
        open={open}
        onClose={onClose}
        title="Session files"
        subtitle={items ? filesSummary(items) : "Loading…"}
        size="lg"
        footer={footer}
        flush
      >
        <div ref={content} tabIndex={-1} className={styles.content}>
          {error ? <p className={styles.empty}>{error}</p> : null}
          {items === null && !error ? <p className={styles.empty}>Loading files…</p> : null}
          {items !== null && items.length === 0 && !error ? (
            <p className={styles.empty}>No files uploaded to this session yet.</p>
          ) : null}
          <ul className={styles.list}>
            {(items ?? []).map((file) => {
              const url = attachmentUrl(host, token, sessionId, file.id);
              const added = referencedIds.has(file.id);
              const view = viewLink(file);
              const thumbnail = pictures.find((picture) => picture.key === file.id)?.thumbnailUrl;
              const face = (
                <>
                  <FileThumb className={styles.thumb} src={thumbnail ?? null} fallback={thumbnail ? url : undefined} />
                  <span className={styles.text}>
                    <FileName name={file.filename} title={file.filename} className={styles.name} />
                    <span className={styles.meta}>
                      {file.origin === "task_output" ? <span className={styles.origin}>task report</span> : null}
                      <span>{typeTag(file.filename, file.kind === "image")}</span>
                      <span>{formatFileSize(file.size)}</span>
                      <span>{formatRelativeTime(new Date(file.uploaded_at * 1000).toISOString())}</span>
                    </span>
                  </span>
                </>
              );
              return (
                <li key={file.id} className={styles.row}>
                  {view ? (
                    <a className={styles.main} href={url} target="_blank" rel="noreferrer" {...view}>
                      {face}
                    </a>
                  ) : (
                    <span className={styles.main}>{face}</span>
                  )}
                  <IconButton
                    label={added ? `${file.filename} added to message` : `Add ${file.filename} to message`}
                    size="sm"
                    disabled={added}
                    onClick={(event) => {
                      keepFocus(event.currentTarget.closest("li"));
                      onReference(file);
                    }}
                  >
                    <Icon name={added ? "check" : "plus"} size={18} />
                  </IconButton>
                  <a
                    className={styles.open}
                    href={url}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={`Open ${file.filename}`}
                    title="Open in new tab"
                  >
                    <Icon name="external" size={18} />
                  </a>
                  <IconButton
                    label={`Delete ${file.filename}`}
                    size="sm"
                    disabled={locked}
                    onClick={(event) => {
                      const row = event.currentTarget.closest("li");
                      keepFocus(row?.nextElementSibling ?? row?.previousElementSibling);
                      void removeFile(file.id, file.filename);
                    }}
                  >
                    <Icon name="trash" size={18} />
                  </IconButton>
                </li>
              );
            })}
          </ul>
        </div>
      </Dialog>
      <ConfirmDialog
        open={open && confirmingClear}
        title="Delete all files"
        detail="Every file uploaded to this session is deleted. This cannot be undone."
        confirmLabel="Delete all"
        onConfirm={removeAll}
        onClose={() => setConfirmingClear(false)}
      />
    </>
  );
}
