"use client";

import { useState, type ReactNode } from "react";

import type { WorkspaceFile } from "@waypoint/web-core/api";
import { previewKind } from "@waypoint/web-core/workspace/preview";

import { Markdown } from "@/components/session/cards/Markdown";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { useImageTrigger } from "@/components/viewer/useImageTrigger";
import { cx } from "@/lib/cx";

import { CodeView } from "./CodeView";
import styles from "./FileContent.module.css";
import { NoPreview } from "./NoPreview";
import { Toolbar } from "./Toolbar";

interface FileContentProps {
  file: Pick<WorkspaceFile, "path" | "content" | "binary" | "size">;
  rawUrl: string;
  // What the toolbar says of the file.
  facts: ReactNode;
  // The Content | Diff toggle of a changed file.
  lead?: ReactNode;
  // Resolves a picture source in the file's own Markdown; without one, sources stay as written.
  assetSrc?: (src: string) => string | undefined;
  // A line about the text shown, under the toolbar.
  notice?: ReactNode;
  // Puts the scrolling body in the Tab order, where nothing else around it would scroll it by keyboard.
  focusable?: boolean;
}

// Its view state (wrap, Markdown view, a failed image) starts over with the file, so the caller keys it
// by file.
export function FileContent({ file, rawUrl, facts, lead, assetSrc, notice, focusable }: FileContentProps) {
  const [wrap, setWrap] = useState(false);
  const [markdown, setMarkdown] = useState<"rendered" | "source">("rendered");
  const [imageFailed, setImageFailed] = useState(false);
  const kind = previewKind(file, imageFailed);
  const picture = useImageTrigger(
    kind === "image"
      ? (image) => ({
          key: file.path,
          name: file.path.slice(file.path.lastIndexOf("/") + 1),
          url: rawUrl,
          previewUrl: rawUrl,
          width: image.naturalWidth || null,
          height: image.naturalHeight || null,
        })
      : null,
  );

  if (kind === "binary" || kind === "too-large" || kind === "image-error") {
    const label = kind === "binary" ? "Binary file" : kind === "too-large" ? "File too large to preview" : "Could not load image";
    return (
      <>
        {lead ? <Toolbar>{lead}</Toolbar> : null}
        <NoPreview label={label} size={file.size} rawUrl={rawUrl} />
      </>
    );
  }

  if (kind === "image") {
    return (
      <>
        <Toolbar>
          {lead}
          {facts}
        </Toolbar>
        <div className={styles.image}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={rawUrl} alt={file.path} className={styles.img} onError={() => setImageFailed(true)} {...picture} />
        </div>
      </>
    );
  }

  const wrapToggle = (
    <IconButton label="Wrap lines" size="sm" aria-pressed={wrap} className={cx(wrap && styles.pressed)} onClick={() => setWrap(!wrap)}>
      <Icon name="wrap" size={17} />
    </IconButton>
  );
  const content = file.content ?? "";
  const tabIndex = focusable ? 0 : undefined;

  if (kind === "markdown") {
    return (
      <>
        <Toolbar
          end={
            <>
              {markdown === "source" ? wrapToggle : null}
              <SegmentedControl
                label="Markdown view"
                size="sm"
                value={markdown}
                onChange={setMarkdown}
                segments={[
                  { value: "rendered", label: "Rendered" },
                  { value: "source", label: "Source" },
                ]}
              />
            </>
          }
        >
          {lead}
          {facts}
        </Toolbar>
        {notice}
        {markdown === "rendered" ? (
          <div className={styles.rendered} tabIndex={tabIndex}>
            <Markdown text={content} imageSrc={assetSrc} />
          </div>
        ) : (
          <CodeView content={content} path={file.path} wrap={wrap} tabIndex={tabIndex} />
        )}
      </>
    );
  }

  return (
    <>
      <Toolbar end={wrapToggle}>
        {lead}
        {facts}
      </Toolbar>
      {notice}
      <CodeView content={content} path={file.path} wrap={wrap} tabIndex={tabIndex} />
    </>
  );
}
