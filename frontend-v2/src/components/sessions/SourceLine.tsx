import Link from "next/link";
import type { ReactNode } from "react";

import { cx } from "@/lib/cx";

import styles from "./SourceLine.module.css";

interface SourceLineProps {
  lead: ReactNode;
  name: string;
  href?: string;
  kind: ReactNode;
  time?: ReactNode;
  className?: string;
}

export function SourceLine({ lead, name, href, kind, time, className }: SourceLineProps) {
  return (
    <div className={cx(styles.source, className)}>
      <span className={styles.lead}>{lead}</span>
      <span className={styles.what}>
        {href ? (
          <Link href={href} className={styles.name}>
            {name}
          </Link>
        ) : (
          <span className={styles.name}>{name}</span>
        )}
        <span className={styles.kind}>{kind}</span>
      </span>
      {time ? <span className={styles.time}>{time}</span> : null}
    </div>
  );
}
