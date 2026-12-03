"use client";

import type { CSSProperties } from "react";

import { useHighlightedFile } from "@waypoint/web-core/hooks/useHighlighted";
import { lineNumberWidth } from "@waypoint/web-core/workspace/preview";

import highlight from "@/components/session/cards/Highlight.module.css";
import { Tokens } from "@/components/session/cards/Tokens";
import { cx } from "@/lib/cx";

import styles from "./CodeView.module.css";

interface CodeViewProps {
  content: string;
  path: string;
  // Long lines wrap instead of scrolling sideways.
  wrap: boolean;
}

// A file's lines with their numbers, highlighted by its extension. It is the last thing in its column,
// so it owns the column's scrolling in both directions.
export function CodeView({ content, path, wrap }: CodeViewProps) {
  const lines = useHighlightedFile(content, path);
  const style = { "--lnw": lineNumberWidth(lines.length) } as CSSProperties;
  return (
    <div className={styles.scroll}>
      <pre className={cx(styles.code, highlight.hl, wrap && styles.wrap)} style={style} role="group" aria-label={`Contents of ${path}`}>
        {lines.map((tokens, index) => (
          <span key={index} className={styles.line}>
            <span className={styles.no} aria-hidden="true">
              {index + 1}
            </span>
            <span className={styles.text}>{tokens.length === 0 ? " " : <Tokens tokens={tokens} />}</span>
          </span>
        ))}
      </pre>
    </div>
  );
}
