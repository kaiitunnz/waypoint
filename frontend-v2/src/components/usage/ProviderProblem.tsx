import type { ProviderProblemView } from "@waypoint/web-core/usagePage";

import { cx } from "@/lib/cx";

import styles from "./ProviderProblem.module.css";

// The words carry the problem; the square only echoes its tone.
export function ProviderProblem({ problem, bare }: { problem: ProviderProblemView; bare: boolean }) {
  return (
    <p className={cx(styles.problem, problem.severity === "soft" && styles.soft, bare && styles.bare)}>
      <span className={styles.lamp} aria-hidden="true" />
      <span className={styles.text}>{problem.text}</span>
      <span className={styles.when}>{problem.when}</span>
    </p>
  );
}
