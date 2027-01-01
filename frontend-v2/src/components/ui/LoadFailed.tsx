import { cx } from "@/lib/cx";

import { ActionChip } from "./ActionChip";
import { Button } from "./Button";
import { Icon } from "./Icon";
import styles from "./LoadFailed.module.css";

interface LoadFailedProps {
  // What did not load.
  title: string;
  // Why, as one sentence.
  detail?: string | null;
  // The way on; left out where there is none.
  onRetry?: () => void;
  // Where the way on is not to load again.
  actionLabel?: string;
  // A line in a list or a pane that still shows, instead of the block that stands for the content.
  line?: boolean;
  className?: string;
}

// The one way v2 says something did not load: the reason and a way on, in the middle of the place
// the content would have taken.
export function LoadFailed({ title, detail, onRetry, actionLabel = "Retry", line, className }: LoadFailedProps) {
  if (line) {
    return (
      <div className={cx(styles.line, className)} role="alert">
        <p>
          {title}
          {detail ? <span className={styles.why}> {detail}</span> : null}
        </p>
        {onRetry ? (
          <ActionChip icon={actionLabel === "Retry" ? "refresh" : undefined} onClick={onRetry}>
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
