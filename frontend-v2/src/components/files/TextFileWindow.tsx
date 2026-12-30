"use client";

import { useCallback, useMemo, useRef } from "react";

import { attachmentUrl, type AttachmentPreview } from "@waypoint/web-core/api";
import { formatFileSize, textCopy, typeTag } from "@waypoint/web-core/attachments";
import { copyText, copyTextSync, lateCopier } from "@waypoint/web-core/clipboard";
import { fetchFile, saveFile } from "@waypoint/web-core/download";
import { useCopied } from "@waypoint/web-core/hooks/use-copied";
import { useAttachmentText } from "@waypoint/web-core/hooks/useAttachmentText";
import { isMarkdownPath } from "@waypoint/web-core/workspace/preview";

import { SessionContextProvider } from "@/components/session/SessionContext";
import { ActionChip, ActionLink } from "@/components/ui/ActionChip";
import { Dialog } from "@/components/ui/Dialog";
import { FileName } from "@/components/ui/FileName";
import { Icon } from "@/components/ui/Icon";
import { IconButton, IconLink } from "@/components/ui/IconButton";
import { useToast } from "@/components/ui/Toast";
import { FileContent } from "@/components/workspace/FileContent";
import { handleAuthFailure } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";

import type { TextFile } from "./TextFileProvider";
import styles from "./TextFileWindow.module.css";

export interface TextFileWindowProps {
  file: TextFile;
  onClose: () => void;
}

const COPY_TOAST = "text-file-copy";

export function TextFileWindow({ file, onClose }: TextFileWindowProps) {
  const { host, token, sessionId, attachmentId, name } = file;
  const pointer = usePointerUI();
  const { toast } = useToast();
  // The sign-in screen takes the page, so the window goes first.
  const signOut = useCallback(() => {
    onClose();
    handleAuthFailure();
  }, [onClose]);
  const { state, retry } = useAttachmentText({ host, token, sessionId, attachmentId, onAuthFailure: signOut });
  const preview = state.status === "ready" ? state.preview : null;
  const rawUrl = attachmentUrl(host, token, sessionId, attachmentId);
  // A file outside any session screen: its Markdown paths stay text.
  const context = useMemo(
    () => ({ host, token, sessionId: "", cwd: "", agentName: "", full: false, structured: true, exited: false, openFiles: null, openPath: null, openDiff: null }),
    [host, token],
  );

  const source = preview ? textCopy(preview) : null;
  const copied = useCopied();
  const reading = useRef(false);
  const copyWhole = useMemo(() => lateCopier(async () => (await fetchFile(rawUrl, name)).text()), [rawUrl, name]);
  const failedCopy = () => toast({ key: COPY_TOAST, message: "Couldn't copy the file", tone: "error" });

  const copy = () => {
    if (!source || !preview) return;
    if (source.from === "shown") {
      const done = () => {
        copied.markCopied();
        if (source.partial) toast({ key: COPY_TOAST, message: `Copied the first ${formatFileSize(preview.content_bytes)}` });
      };
      // The sync copy runs inside the tap; the async one is refused outside it on iOS.
      if (copyTextSync(source.text)) done();
      else void copyText(source.text).then((ok) => (ok ? done() : failedCopy()));
      return;
    }
    if (reading.current) return;
    reading.current = true;
    void copyWhole().then((outcome) => {
      reading.current = false;
      const size = formatFileSize(preview.size);
      if (outcome === "copied") {
        copied.markCopied();
        toast({ key: COPY_TOAST, message: `Copied all ${size}` });
      } else if (outcome === "tap-again") {
        toast({ key: COPY_TOAST, message: `Read ${size}. ${pointer ? "Click" : "Tap"} Copy again` });
      } else {
        failedCopy();
      }
    });
  };

  const saving = useRef(false);
  const download = () => {
    if (saving.current) return;
    saving.current = true;
    // Where the whole file is shown the page holds its bytes, so a share starts inside the tap.
    const shown = preview && !preview.binary && !preview.truncated ? preview : null;
    const bytes = shown ? new File([shown.content ?? ""], name, { type: shown.mime }) : undefined;
    saveFile({ url: rawUrl, name, file: bytes, share: !pointer })
      .catch(() => toast({ message: "Couldn't download the file", tone: "error" }))
      .finally(() => {
        saving.current = false;
      });
  };

  const canCopy = preview ? !preview.binary : state.status === "loading";
  const copyLabel = copied.copied ? "Copied" : "Copy contents";
  const header = (
    <div className={styles.header}>
      <h2 className={styles.title}>
        <FileName name={name} title={name} />
      </h2>
      {state.status === "gone" ? null : (
        <div className={styles.actions}>
          {pointer ? (
            <>
              {canCopy ? (
                <ActionChip icon={copied.copied ? "check" : "copy"} disabled={!source} title={copyLabel} onClick={copy}>
                  <span className={styles.label}>{copyLabel}</span>
                </ActionChip>
              ) : null}
              <ActionLink icon="external" href={rawUrl} target="_blank" rel="noreferrer" title="Open in new tab">
                <span className={styles.label}>Open in new tab</span>
              </ActionLink>
              <ActionChip icon="download" title="Download" onClick={download}>
                <span className={styles.label}>Download</span>
              </ActionChip>
            </>
          ) : (
            <>
              {canCopy ? (
                <IconButton label={copyLabel} disabled={!source} onClick={copy}>
                  <Icon name={copied.copied ? "check" : "copy"} size={20} />
                </IconButton>
              ) : null}
              <IconLink label="Open in new tab" href={rawUrl} target="_blank" rel="noreferrer">
                <Icon name="external" size={20} />
              </IconLink>
              <IconButton label="Download" onClick={download}>
                <Icon name="download" size={20} />
              </IconButton>
            </>
          )}
        </div>
      )}
    </div>
  );

  return (
    <Dialog open onClose={onClose} title={name} header={header} size="xl" tall flush>
      <SessionContextProvider value={context}>
        <div className={styles.content}>
          {state.status === "loading" ? (
            <p className={styles.note}>Loading…</p>
          ) : state.status === "gone" ? (
            <p className={styles.note}>File no longer available</p>
          ) : state.status === "error" ? (
            <div className={styles.note}>
              <p>{`Couldn't read the file: ${state.message}`}</p>
              <ActionChip icon="refresh" onClick={retry}>
                Retry
              </ActionChip>
            </div>
          ) : (
            <Shown preview={state.preview} name={name} rawUrl={rawUrl} onDownload={download} />
          )}
        </div>
      </SessionContextProvider>
    </Dialog>
  );
}

function Shown({ preview, name, rawUrl, onDownload }: { preview: AttachmentPreview; name: string; rawUrl: string; onDownload: () => void }) {
  if (preview.binary) {
    return (
      <div className={styles.note}>
        <p>Not a text file</p>
        <p>{formatFileSize(preview.size)}</p>
      </div>
    );
  }
  return (
    <FileContent
      file={{ path: name, content: preview.content, binary: false, size: preview.size }}
      rawUrl={rawUrl}
      facts={
        <span>
          {isMarkdownPath(name) ? "Markdown" : typeTag(name, false)} · {formatFileSize(preview.size)}
        </span>
      }
      notice={
        preview.truncated ? (
          <div className={styles.cut}>
            <span>
              Start of the file: the first {formatFileSize(preview.content_bytes)} of {formatFileSize(preview.size)}
            </span>
            <ActionChip icon="download" onClick={onDownload}>
              Download
            </ActionChip>
          </div>
        ) : null
      }
      focusable
    />
  );
}
