import { errorSentence } from "@waypoint/web-core/errors";

import { cx } from "@/lib/cx";

import { ActionChip } from "./ActionChip";
import { Button } from "./Button";
import { Icon } from "./Icon";
import styles from "./LoadFailed.module.css";

interface LoadFailedProps {
  // What did not load, without a full stop.
  title: string;
  // Why: what was thrown, or a sentence.
  error?: unknown;
  // The way on; left out where there is none.
  onRetry?: () => void;
  // Where the way on is not to load again.
  actionLabel?: string;
  // A line in a list or a pane that still shows, instead of the block that stands for the content.
  line?: boolean;
  className?: string;
}

// Something did not load, with the reason and a way on: a block where the content would be, or a
// `line`.
export function LoadFailed({ title, error, onRetry, actionLabel = "Retry", line, className }: LoadFailedProps) {
  const detail = error === undefined || error === null ? null : errorSentence(error, "Something went wrong");
  if (line) {
    return (
      <div className={cx(styles.line, className)} role="alert">
        <p>
          {title}.
          {detail ? <span className={styles.why}> {detail}</span> : null}
        </p>
        {onRetry ? (
          <ActionChip icon="refresh" onClick={onRetry}>
            {actionLabel}
          </ActionChip>
        ) : null}
      </div>
    );
  }
  return (
    <div className={cx(styles.block, className)} role="alert">
      <span className={styles.glyph}>
        <Icon name="alert" size={24} />
      </span>
      <p className={styles.title}>{title}</p>
      {detail ? <p className={styles.detail}>{detail}</p> : null}
      {onRetry ? (
        <Button className={styles.retry} onClick={onRetry}>
          {actionLabel}
        </Button>
      ) : null}
    </div>
  );
}
