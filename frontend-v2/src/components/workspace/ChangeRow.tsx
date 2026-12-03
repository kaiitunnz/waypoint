"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";

import type { WorkspaceGitFileStatus } from "@waypoint/web-core/api";
import { statusSignature } from "@waypoint/web-core/workspace/diffStats";
import { gitBadge, renameTitle, splitDir } from "@waypoint/web-core/workspace/gitChanges";

import { DiffStat } from "@/components/session/cards/DiffStat";
import { PathLabel } from "@/components/session/cards/PathLabel";
import { FileName } from "@/components/ui/FileName";
import { cx } from "@/lib/cx";

import styles from "./ChangeRow.module.css";
import { GitBadge } from "./GitBadge";
import { useShown } from "./Shown";
import { useInView } from "./useInView";
import { useWorkspace } from "./WorkspaceProvider";

interface ChangeRowProps {
  file: WorkspaceGitFileStatus;
  staged: boolean;
  selected: boolean;
  onOpen: () => void;
}

// A changed file. Its ±counts are read once the row is on screen, in a tab that is in front.
export function ChangeRow({ file, staged, selected, onOpen }: ChangeRowProps) {
  const { stats } = useWorkspace();
  const { get, request, release, subscribe } = stats;
  const [ref, inView] = useInView<HTMLButtonElement>();
  const shown = useShown();
  const visible = inView && shown;
  const key = useMemo(() => ({ path: file.path, staged, signature: statusSignature(file) }), [file, staged]);
  useEffect(() => {
    if (!visible) return;
    request(key);
    return () => release(key);
  }, [visible, key, request, release]);
  // The row repaints when its own count lands, and nothing else does.
  const stat = useSyncExternalStore(
    subscribe,
    () => get(key),
    () => undefined,
  );
  const { name, dir } = splitDir(file.path);

  return (
    <button
      ref={ref}
      type="button"
      className={cx(styles.row, selected && styles.selected)}
      aria-current={selected ? "true" : undefined}
      title={renameTitle(file)}
      onClick={onOpen}
    >
      <GitBadge badge={gitBadge(file)} className={styles.badge} />
      <FileName name={name} className={styles.name} />
      {stat ? <DiffStat additions={stat.additions} deletions={stat.deletions} className={styles.stat} /> : null}
      {dir ? <PathLabel dir={dir} base="" full={dir} className={styles.dir} /> : null}
    </button>
  );
}
