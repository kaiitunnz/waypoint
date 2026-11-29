import type { ReactNode } from "react";

import type { DetailRow } from "@waypoint/web-core/session/sessionDetails";

import { CopyButton } from "@/components/session/cards/CopyButton";
import { PathLabel } from "@/components/session/cards/PathLabel";

import { Section } from "./Section";
import styles from "./DetailsSection.module.css";

function Value({ row }: { row: DetailRow }) {
  // A machine string or path has no file name, so the whole value is cut from its left.
  if (row.kind === "machine") return <PathLabel dir={row.value} base="" full={row.value} folder />;
  return (
    <span className={styles.text}>
      {row.value}
      {row.note ? <span className={styles.note}>{row.note}</span> : null}
    </span>
  );
}

// A row of the list whose value is a control.
export function ControlRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className={styles.row}>
      <dt className={styles.label}>{label}</dt>
      <dd className={styles.control}>{children}</dd>
    </div>
  );
}

interface DetailsSectionProps {
  rows: DetailRow[];
  // Rows after the details: the controls that belong with them.
  children?: ReactNode;
}

export function DetailsSection({ rows, children }: DetailsSectionProps) {
  return (
    <Section title="Details">
      <dl className={styles.list}>
        {rows.map((row) => (
          <div key={row.id} className={styles.row}>
            <dt className={styles.label}>{row.label}</dt>
            <dd className={styles.value}>
              <Value row={row} />
              {row.kind === "machine" ? <CopyButton text={row.value} label={`Copy ${row.label.toLowerCase()}`} className={styles.copy} /> : null}
            </dd>
          </div>
        ))}
        {children}
      </dl>
    </Section>
  );
}
