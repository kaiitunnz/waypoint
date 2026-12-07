import type { UsageWindowView } from "@waypoint/web-core/usagePage";

import { Meter, meterTone } from "@/components/ui/Meter";
import { cx } from "@/lib/cx";

import styles from "./WindowRows.module.css";

export function WindowRows({ account, windows }: { account: string; windows: UsageWindowView[] }) {
  return (
    <div className={styles.frame}>
      <div className={styles.windows}>
        {windows.map((window) => (
          <div key={window.id} className={cx(styles.window, window.past && styles.past)}>
            <span className={styles.title}>{window.title}</span>
            <Meter
              value={window.percent}
              tone={window.past ? "faint" : meterTone(window.tone, "calm")}
              label={`${account} ${window.title} used`}
              className={styles.meter}
            />
            <span className={cx(styles.percent, window.tone !== "good" && styles.hot)}>
              {window.percent === null ? "—" : `${window.percent}%`}
            </span>
            {window.reset || window.tokens ? (
              <span className={styles.meta}>
                {window.reset ? <span className={styles.reset}>{window.reset}</span> : null}
                {window.tokens ? <span className={styles.tokens}>{window.tokens}</span> : null}
              </span>
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
}
