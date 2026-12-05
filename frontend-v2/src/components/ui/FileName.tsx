import { splitFileName } from "@waypoint/web-core/workspacePaths";

import { cx } from "@/lib/cx";

import { HighlightedText } from "./HighlightedText";
import { VisuallyHidden } from "./VisuallyHidden";
import styles from "./FileName.module.css";

interface FileNameProps {
  name: string;
  // Fuzzy-match positions in `name` to show in bold.
  positions?: ReadonlyArray<number>;
  title?: string;
  className?: string;
  // How many characters before the extension stay with it; an id keeps more.
  keep?: number;
}

// A file name, or any name whose end tells it apart, on one line that gives up the middle first:
// the extension and the characters before it stay. The two parts are flex items, which read and
// copy as separate blocks, so the whole name is carried once for assistive technology.
export function FileName({ name, positions = [], title, className, keep }: FileNameProps) {
  const { head, tail } = splitFileName(name, keep);
  return (
    <span className={cx(styles.name, className)} title={title}>
      {head ? (
        <span className={styles.head} aria-hidden="true">
          <HighlightedText text={head} positions={positions} />
        </span>
      ) : null}
      <span className={styles.tail} aria-hidden="true">
        <HighlightedText text={tail} positions={positions.map((position) => position - head.length)} />
      </span>
      <VisuallyHidden>{name}</VisuallyHidden>
    </span>
  );
}
