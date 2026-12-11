"use client";

import "katex/dist/katex.min.css";

import { createContext, memo, useContext, type ComponentPropsWithoutRef, type CSSProperties } from "react";
import Link from "next/link";
import ReactMarkdown, { type Components } from "react-markdown";

import {
  COMMON_REHYPE_PLUGINS,
  COMMON_REMARK_PLUGINS,
  orderedListMarkerDigits,
  rehypeAppendReserve,
} from "@waypoint/web-core/markdown";
import { isPlainPrimaryClick } from "@waypoint/web-core/keyboard";
import { sessionFilesHref } from "@waypoint/web-core/shellNav";
import { isWorkspacePathHref, remarkLinkifyPaths } from "@waypoint/web-core/workspacePaths";

import { useSessionContext } from "../SessionContext";
import { CodeBlock } from "./CodeBlock";
import styles from "./Markdown.module.css";
import { useScrollFit } from "./useScrollFit";

// Hoisted so the plugin arrays and component overrides keep one identity across
// renders; with memo(), unchanged text skips the parse while a reply streams.
// remarkLinkifyPaths runs after remarkMath so a path-like TeX fragment is math.
const REMARK_PLUGINS = [...COMMON_REMARK_PLUGINS, remarkLinkifyPaths];
const REHYPE_PLUGINS = COMMON_REHYPE_PLUGINS;
const REHYPE_PLUGINS_RESERVED = [...COMMON_REHYPE_PLUGINS, rehypeAppendReserve];

function MarkdownAnchor({ href, title, children, ...rest }: ComponentPropsWithoutRef<"a">) {
  const { sessionId, openPath } = useSessionContext();
  if (href && isWorkspacePathHref(href)) {
    // Without a session there are no files to open.
    if (!sessionId) return <span className={styles.path}>{children}</span>;
    // A path linkified out of plain text carries data-wp-bare.
    const bare = (rest as { "data-wp-bare"?: string })["data-wp-bare"] === "true";
    return (
      <Link
        href={sessionFilesHref(sessionId, href)}
        className={styles.path}
        onClick={(event) => {
          // A new-tab or new-window click keeps the page link; a plain click opens the explorer in place.
          if (!openPath || event.defaultPrevented || !isPlainPrimaryClick(event)) return;
          event.preventDefault();
          openPath(href, { bare });
        }}
      >
        {children}
      </Link>
    );
  }
  return (
    <a href={href} title={title} rel="noreferrer" target="_blank">
      {children}
    </a>
  );
}

// Resolves an image source in a file's own Markdown; unset in a transcript, which leaves sources as written.
type MarkdownImageSrc = (src: string) => string | undefined;
const ImageSrc = createContext<MarkdownImageSrc | undefined>(undefined);

function MarkdownImage({ src, alt, title, width, height }: ComponentPropsWithoutRef<"img">) {
  const resolve = useContext(ImageSrc);
  const resolved = typeof src === "string" ? resolve?.(src) : undefined;
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={resolved ?? src} alt={alt} title={title} width={width} height={height} />;
}

function MarkdownTable({ children }: ComponentPropsWithoutRef<"table">) {
  const scroller = useScrollFit<HTMLDivElement>(children);
  return (
    <div ref={scroller} className={styles.table}>
      <table>{children}</table>
    </div>
  );
}

// The column cap sits on a block inside the cell, which a formula can widen. `style` is the
// column's alignment.
function markdownCell(Tag: "td" | "th") {
  return function MarkdownCell({ style, children }: ComponentPropsWithoutRef<"td">) {
    return (
      <Tag style={style}>
        <div className={styles.cell}>{children}</div>
      </Tag>
    );
  };
}

const COMPONENTS: Components = {
  a: MarkdownAnchor,
  img: MarkdownImage,
  pre({ children }) {
    return <CodeBlock className={styles.codeblock}>{children}</CodeBlock>;
  },
  table: MarkdownTable,
  td: markdownCell("td"),
  th: markdownCell("th"),
  ol({ node, start, style, children, ...props }) {
    const items = node?.children.filter((child) => child.type === "element" && child.tagName === "li").length ?? 1;
    const markerStyle = { ...style, "--ol-marker-digits": orderedListMarkerDigits(start, items) } as CSSProperties;
    return (
      <ol start={start} style={markerStyle} {...props}>
        {children}
      </ol>
    );
  },
};

interface MarkdownProps {
  text: string;
  // Leave room on the last line for a bubble's time and copy button.
  reserve?: boolean;
  imageSrc?: MarkdownImageSrc;
}

export const Markdown = memo(function Markdown({ text, reserve, imageSrc }: MarkdownProps) {
  return (
    <div className={styles.md}>
      <ImageSrc.Provider value={imageSrc}>
        <ReactMarkdown
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={reserve ? REHYPE_PLUGINS_RESERVED : REHYPE_PLUGINS}
          components={COMPONENTS}
        >
          {text}
        </ReactMarkdown>
      </ImageSrc.Provider>
    </div>
  );
});
