"use client";

import { type CSSProperties, Fragment, useState } from "react";

import { formatFileSize } from "@waypoint/web-core/attachments";
import { MarkdownMessage } from "@/components/MarkdownMessage";
import type { WorkspaceFile } from "@waypoint/web-core/api";
import { useHighlightedFile } from "@waypoint/web-core/hooks/useHighlighted";
import { lineNumberWidth, previewKind } from "@waypoint/web-core/workspace/preview";

interface FilePreviewProps {
  file: WorkspaceFile;
  rawUrl: string;
}

export function FilePreview({ file, rawUrl }: FilePreviewProps) {
  const [softWrap, setSoftWrap] = useState(false);
  const [mdView, setMdView] = useState<"rendered" | "source">("rendered");
  const [imageError, setImageError] = useState(false);

  // The server reports a PNG or JPEG as binary, and v1 shows it as a binary file.
  const kind = previewKind(file, imageError, { imageFirst: false });

  if (kind === "binary" || kind === "too-large") {
    return (
      <div className="wp-file-binary">
        <span className="wp-file-binary-icon" aria-hidden="true">⬜</span>
        <p className="wp-file-binary-label">
          {kind === "binary" ? "Binary file" : "File too large to preview"}
        </p>
        <p className="wp-file-binary-size">{formatFileSize(file.size)}</p>
        <a
          href={rawUrl}
          target="_blank"
          rel="noreferrer"
          className="secondary wp-file-binary-open"
        >
          Open raw ↗
        </a>
      </div>
    );
  }

  if (kind === "image") {
    return (
      <div className="wp-file-image">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={rawUrl}
          alt={file.path}
          className="wp-file-img"
          onError={() => setImageError(true)}
        />
      </div>
    );
  }

  if (kind === "image-error") {
    return (
      <div className="wp-file-binary">
        <span className="wp-file-binary-icon" aria-hidden="true">⬜</span>
        <p className="wp-file-binary-label">Could not load image</p>
        <p className="wp-file-binary-size">{formatFileSize(file.size)}</p>
        <a
          href={rawUrl}
          target="_blank"
          rel="noreferrer"
          className="secondary wp-file-binary-open"
        >
          Open raw ↗
        </a>
      </div>
    );
  }

  if (kind === "markdown") {
    return (
      <div className="wp-file-markdown">
        <div className="wp-md-toggle">
          <button
            type="button"
            className={`wp-md-btn${mdView === "rendered" ? " active" : ""}`}
            onClick={() => setMdView("rendered")}
          >
            Rendered
          </button>
          <button
            type="button"
            className={`wp-md-btn${mdView === "source" ? " active" : ""}`}
            onClick={() => setMdView("source")}
          >
            Source
          </button>
        </div>
        {mdView === "rendered" ? (
          <div className="wp-md-rendered">
            <MarkdownMessage text={file.content ?? ""} />
          </div>
        ) : (
          <FileCodeView
            content={file.content ?? ""}
            path={file.path}
            softWrap={softWrap}
            setSoftWrap={setSoftWrap}
          />
        )}
      </div>
    );
  }

  return (
    <FileCodeView
      content={file.content ?? ""}
      path={file.path}
      softWrap={softWrap}
      setSoftWrap={setSoftWrap}
    />
  );
}

function FileCodeView({
  content,
  path,
  softWrap,
  setSoftWrap,
}: {
  content: string;
  path: string;
  softWrap: boolean;
  setSoftWrap: (v: boolean) => void;
}) {
  const lines = useHighlightedFile(content, path);
  const lnw = lineNumberWidth(lines.length);
  return (
    <div className="wp-code-wrap">
      <div className="wp-code-toolbar">
        <span className="wp-code-lang">{path.split("/").pop()}</span>
        <button
          type="button"
          className={`wp-wrap-toggle${softWrap ? " active" : ""}`}
          onClick={() => setSoftWrap(!softWrap)}
          title={softWrap ? "Disable soft wrap" : "Enable soft wrap"}
        >
          wrap
        </button>
      </div>
      <pre
        className={`diff-code wp-code-pre wp-hl${softWrap ? " soft-wrap" : ""}`}
        style={{ "--lnw": lnw } as CSSProperties}
        aria-label={`Contents of ${path}`}
      >
        {lines.map((tokens, idx) => (
          <span key={idx} className="wp-code-line">
            <span className="wp-line-num">{idx + 1}</span>
            <span className="wp-line-text">
              {tokens.length === 0
                ? " "
                : tokens.map((token, i) =>
                    token.className ? (
                      <span key={i} className={token.className}>
                        {token.text}
                      </span>
                    ) : (
                      <Fragment key={i}>{token.text}</Fragment>
                    ),
                  )}
            </span>
          </span>
        ))}
      </pre>
    </div>
  );
}
