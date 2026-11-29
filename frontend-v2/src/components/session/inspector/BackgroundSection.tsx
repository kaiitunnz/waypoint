"use client";

import { useState } from "react";

import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { backgroundCountText, backgroundStatusLine, type BackgroundTasks } from "@waypoint/web-core/session/backgroundTasks";
import { TASK_NOTIFICATION_BADGES } from "@waypoint/web-core/session/taskNotificationView";

import { Disclosure } from "@/components/session/cards/Disclosure";
import { ToolGlyph } from "@/components/session/cards/ToolGlyph";
import { cx } from "@/lib/cx";

import { Section } from "./Section";
import styles from "./BackgroundSection.module.css";

// Rows shown before the rest fold behind "Show all".
const SHOWN = 3;

// The tasks the agent started in the background and watches: commands, subagents, monitors.
export function BackgroundSection({ tasks }: { tasks: BackgroundTasks }) {
  // Ages move on.
  useServerNow(30_000);
  const [all, setAll] = useState(false);
  const rows = [...tasks.running, ...tasks.finished];
  const shown = all ? rows : rows.slice(0, SHOWN);
  return (
    <Section title="Background" count={backgroundCountText(tasks)}>
      <ul className={styles.tasks}>
        {shown.map((task) => {
          const badge = TASK_NOTIFICATION_BADGES[task.kind];
          return (
            <li key={task.id} className={styles.task}>
              <ToolGlyph glyph={badge.glyph} family={badge.family} className={styles.glyph} aria-hidden="true" />
              <span className={cx(styles.label, task.labelKind === "command" && styles.command)}>{task.label}</span>
              <span className={styles.status}>{backgroundStatusLine(task)}</span>
            </li>
          );
        })}
      </ul>
      {rows.length > SHOWN ? (
        <div className={styles.more}>
          <Disclosure open={all} total={rows.length} noun="tasks" onToggle={() => setAll(!all)} />
        </div>
      ) : null}
    </Section>
  );
}
