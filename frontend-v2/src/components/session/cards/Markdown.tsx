"use client";

import "katex/dist/katex.min.css";

import { memo, type ComponentPropsWithoutRef, type CSSProperties } from "react";
import Link from "next/link";
import ReactMarkdown, { type Components } from "react-markdown";

import {
  COMMON_REHYPE_PLUGINS,
  COMMON_REMARK_PLUGINS,
  orderedListMarkerDigits,
  rehypeAppendReserve,
} from "@waypoint/web-core/markdown";
import { sessionFilesHref } from "@waypoint/web-core/shellNav";
import { isWorkspacePathHref, remarkLinkifyPaths } from "@waypoint/web-core/workspacePaths";

import { useSessionContext } from "../SessionContext";
import { CodeBlock } from "./CodeBlock";
import styles from "./Markdown.module.css";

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
          if (!openPath || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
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

const COMPONENTS: Components = {
  a: MarkdownAnchor,
  pre({ children }) {
    return <CodeBlock className={styles.codeblock}>{children}</CodeBlock>;
  },
  table({ children }) {
    return (
      <div className={styles.table}>
        <table>{children}</table>
      </div>
    );
  },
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
}

export const Markdown = memo(function Markdown({ text, reserve }: MarkdownProps) {
  return (
    <div className={styles.md}>
      <ReactMarkdown
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={reserve ? REHYPE_PLUGINS_RESERVED : REHYPE_PLUGINS}
        components={COMPONENTS}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
});
