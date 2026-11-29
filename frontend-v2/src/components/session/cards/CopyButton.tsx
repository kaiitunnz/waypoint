"use client";

import { copyText, copyTextSync } from "@waypoint/web-core/clipboard";
import { useCopied } from "@waypoint/web-core/hooks/use-copied";

import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import styles from "./CopyButton.module.css";

interface CopyButtonProps {
  text: string;
  label?: string;
  className?: string;
}

export function CopyButton({ text, label = "Copy", className }: CopyButtonProps) {
  const { copied, markCopied } = useCopied();
  return (
    <button
      type="button"
      className={cx(styles.copy, className)}
      aria-label={copied ? "Copied" : label}
      onClick={() => {
        // The sync copy runs inside the tap; the async one is refused outside it on iOS.
        if (copyTextSync(text)) {
          markCopied();
          return;
        }
        void copyText(text).then((ok) => {
          if (ok) markCopied();
        });
      }}
    >
      <Icon name={copied ? "check" : "copy"} size={13} strokeWidth={1.9} />
    </button>
  );
}
