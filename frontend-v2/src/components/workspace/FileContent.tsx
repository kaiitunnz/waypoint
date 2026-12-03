"use client";

import { useCallback, useState, type ReactNode } from "react";

import type { WorkspaceFile } from "@waypoint/web-core/api";
import { markdownAssetPath, previewKind } from "@waypoint/web-core/workspace/preview";

import { Markdown } from "@/components/session/cards/Markdown";
import { Icon } from "@/components/ui/Icon";
import { IconButton } from "@/components/ui/IconButton";
import { SegmentedControl } from "@/components/ui/SegmentedControl";
import { cx } from "@/lib/cx";

import { CodeView } from "./CodeView";
import styles from "./FileContent.module.css";
import { NoPreview } from "./NoPreview";
import { Toolbar } from "./Toolbar";

interface FileContentProps {
  file: WorkspaceFile;
  rawUrl: string;
  // Its size and when it was edited.
  facts: ReactNode;
  // The Content | Diff toggle of a changed file.
  lead: ReactNode;
}

// A file's Content: code, rendered or source Markdown, an image, or why there is nothing to show.
// Its view state (wrap, Markdown view, a failed image) starts over with the file: the caller keys it.
export function FileContent({ file, rawUrl, facts, lead }: FileContentProps) {
  const [wrap, setWrap] = useState(false);
  const [markdown, setMarkdown] = useState<"rendered" | "source">("rendered");
  const [imageFailed, setImageFailed] = useState(false);
  const kind = previewKind(file, imageFailed);
  // An image the Markdown embeds is read from the workspace, beside the file or from its root.
  const assetSrc = useCallback(
    (src: string) => {
      const path = markdownAssetPath(file.path, src);
      if (!path) return undefined;
      const url = new URL(rawUrl, window.location.href);
      url.searchParams.set("path", path);
      return url.toString();
    },
    [file.path, rawUrl],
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
          <img src={rawUrl} alt={file.path} className={styles.img} onError={() => setImageFailed(true)} />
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
        {markdown === "rendered" ? (
          <div className={styles.rendered}>
            <Markdown text={content} imageSrc={assetSrc} />
          </div>
        ) : (
          <CodeView content={content} path={file.path} wrap={wrap} />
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
      <CodeView content={content} path={file.path} wrap={wrap} />
    </>
  );
}
