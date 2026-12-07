import type { ProviderProblem as Problem } from "@waypoint/web-core/usagePage";

import { cx } from "@/lib/cx";

import styles from "./ProviderProblem.module.css";

// What went wrong with a provider and when it last worked. The words carry it; the square only echoes the tone.
export function ProviderProblem({ problem, bare }: { problem: Problem; bare: boolean }) {
  return (
    <p className={cx(styles.problem, problem.severity === "hard" ? styles.hard : styles.soft, bare && styles.bare)}>
      <span className={styles.lamp} aria-hidden="true" />
      <span className={styles.text}>{problem.text}</span>
      <span className={styles.when}>{problem.when}</span>
    </p>
  );
}
