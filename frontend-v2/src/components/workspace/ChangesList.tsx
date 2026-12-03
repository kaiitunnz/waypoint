"use client";

import { useState } from "react";

import type { WorkspaceGitFileStatus } from "@waypoint/web-core/api";
import type { ChangeGroups } from "@waypoint/web-core/workspace/gitChanges";

import { ActionChip } from "@/components/ui/ActionChip";
import { cx } from "@/lib/cx";

import { ChangeRow } from "./ChangeRow";
import styles from "./ChangesList.module.css";

interface ChangesListProps {
  groups: ChangeGroups;
  isSelected: (file: WorkspaceGitFileStatus, staged: boolean) => boolean;
  onOpen: (file: WorkspaceGitFileStatus, staged: boolean) => void;
  // "auto" names the groups only where both have files.
  labels?: "auto" | "always";
  // Rows shown before "Show all"; none for no cap.
  limit?: number;
  // A group's label stays at the top of its scroller while its rows pass under it.
  sticky?: boolean;
}

// The changed files in their Staged and Unstaged groups. A file staged and edited since is in both,
// each row opening its own diff.
export function ChangesList({ groups, isSelected, onOpen, labels = "auto", limit, sticky }: ChangesListProps) {
  const [all, setAll] = useState(false);
  const total = groups.staged.length + groups.unstaged.length;
  const capped = limit !== undefined && !all && total > limit;
  const staged = capped ? groups.staged.slice(0, limit) : groups.staged;
  const unstaged = capped ? groups.unstaged.slice(0, Math.max(0, limit - staged.length)) : groups.unstaged;
  const sections = [
    { name: "Staged", staged: true, files: staged, count: groups.staged.length },
    { name: "Unstaged", staged: false, files: unstaged, count: groups.unstaged.length },
  ];
  const named = labels === "always" || groups.showLabels;
  return (
    <div className={styles.list}>
      {sections.map((section) =>
        section.count === 0 || (capped && section.files.length === 0) ? null : (
          <section key={section.name} aria-label={named ? section.name : undefined}>
            {named ? (
              <h3 className={cx(styles.label, sticky && styles.sticky)}>
                {section.name}
                <span className={styles.count}>{section.count}</span>
              </h3>
            ) : null}
            <ul className={styles.rows}>
              {section.files.map((file) => (
                <li key={file.path}>
                  <ChangeRow file={file} staged={section.staged} selected={isSelected(file, section.staged)} onOpen={() => onOpen(file, section.staged)} />
                </li>
              ))}
            </ul>
          </section>
        ),
      )}
      {limit !== undefined && total > limit ? (
        <div className={styles.more}>
          <ActionChip onClick={() => setAll(!all)}>{all ? "Show less" : `Show all ${total}`}</ActionChip>
        </div>
      ) : null}
    </div>
  );
}
