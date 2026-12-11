"use client";

import { useMemo, type ReactNode } from "react";

import { useHighlightedFence } from "@waypoint/web-core/hooks/useHighlighted";
import { fenceLanguage, nodeToText } from "@waypoint/web-core/markdownCode";

import { Cut } from "@/components/ui/Reveal";
import { cx } from "@/lib/cx";

import styles from "./CodeBlock.module.css";
import { CopyButton } from "./CopyButton";
import highlight from "./Highlight.module.css";
import { Tokens } from "./Tokens";
import { useScrollFit } from "./useScrollFit";

interface CodeBlockProps {
  // The host's spacing around the block.
  className?: string;
  // The `pre` element's children from react-markdown: the `code` element, which carries the fence's language.
  children?: ReactNode;
}

export function CodeBlock({ className, children }: CodeBlockProps) {
  const code = useMemo(() => nodeToText(children).replace(/\n$/, ""), [children]);
  const lang = useMemo(() => fenceLanguage(children), [children]);
  const lines = useHighlightedFence(code, lang);
  const pre = useScrollFit<HTMLPreElement>(lines ?? code);

  const copy = <CopyButton text={code} className={lang ? styles.barCopy : styles.gutterCopy} label="Copy code" />;

  return (
    <div className={cx(styles.block, lang ? styles.withBar : styles.withGutter, className)}>
      {lang ? (
        <div className={styles.codehead}>
          <Cut className={styles.codelang} text={lang} />
          {copy}
        </div>
      ) : null}
      <pre ref={pre} className={cx(styles.pre, lines && highlight.hl)}>
        {lines
          ? lines.map((tokens, index) => (
              <span key={index}>
                {index > 0 ? "\n" : null}
                <Tokens tokens={tokens} />
              </span>
            ))
          : children}
      </pre>
      {lang ? null : copy}
    </div>
  );
}
