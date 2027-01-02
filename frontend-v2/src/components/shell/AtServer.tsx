"use client";

import type { ReactNode } from "react";

import { serverSuffix } from "@waypoint/web-core/merged";

import { cx } from "@/lib/cx";
import { useShellData } from "@/lib/shell-data";

import styles from "./AtServer.module.css";
import { useShowsServer } from "./ShowsServer";

// `text` with the server in scope after it, as "<text> @ <server>". A line too narrow for both cuts
// the text.
export function AtServer({ text, className }: { text?: ReactNode; className?: string }) {
  const { saved } = useShellData();
  if (!useShowsServer()) return <>{text}</>;
  const after = Boolean(text);
  return (
    <span className={cx(styles.at, className)}>
      {after ? <span className={styles.text}>{text}</span> : null}
      <span className={styles.server}>{serverSuffix(saved.name, after)}</span>
    </span>
  );
}
