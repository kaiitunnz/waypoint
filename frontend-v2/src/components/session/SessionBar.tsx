"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { flushSync } from "react-dom";

import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import type { TitleEditControls } from "@waypoint/web-core/hooks/useTitleEdit";
import type { SessionStanding } from "@waypoint/web-core/sessionPresentation";

import { Badge } from "@/components/ui/Badge";
import { GlassBar } from "@/components/ui/GlassBar";
import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import { PanelButton, type PanelControl } from "./PanelButton";
import { SessionStatusLine } from "./SessionStatusLine";
import { TitleInput } from "./TitleInput";
import styles from "./SessionBar.module.css";

interface SessionBarProps {
  title: string;
  standing: SessionStanding | null;
  agent: string;
  othersNeedYou: number;
  // Renames the title where it shows; null where the session cannot be renamed.
  edit: TitleEditControls | null;
  onSwitch: () => void;
  // Where there is room for the side panels beside the conversation.
  rail?: PanelControl;
  pane?: PanelControl;
  view: ReactNode;
  overflow: ReactNode;
}

type TitleTextProps = Pick<SessionBarProps, "title" | "standing" | "agent">;

const switchLabel = (title: string, standing: SessionStanding | null) =>
  standing ? `${title}. ${standing.word}. Switch session` : `${title}. Switch session`;

function TitleText({ title, standing, agent }: TitleTextProps) {
  return (
    <>
      <span className={styles.nameRow}>
        <span className={styles.name}>{title}</span>
        <Icon name="chevron-down" size={14} strokeWidth={2} />
      </span>
      {standing ? <SessionStatusLine standing={standing} agent={agent} className={styles.sub} /> : null}
    </>
  );
}

// A tap switches; a long press turns the title into its field when the finger lifts.
function EditableTitle({ title, standing, agent, edit, onSwitch }: TitleTextProps & { edit: TitleEditControls; onSwitch: () => void }) {
  const { editing, start, triggerRef, inputProps } = edit;
  const [held, setHeld] = useState(false);
  const press = useLongPress(
    () => setHeld(true),
    (lifted) => {
      // Flushed, so the field takes the focus within the release.
      flushSync(() => {
        setHeld(false);
        if (lifted) start();
      });
    },
  );
  if (editing) {
    return (
      <span className={styles.field}>
        <TitleInput {...inputProps} />
      </span>
    );
  }
  return (
    <button
      {...press}
      ref={triggerRef}
      type="button"
      className={cx(styles.title, held && styles.held)}
      onClick={onSwitch}
      aria-label={switchLabel(title, standing)}
    >
      <TitleText title={title} standing={standing} agent={agent} />
    </button>
  );
}

// Touch has no nav rail, so this header holds the way back.
export function SessionBar({ title, standing, agent, othersNeedYou, edit, onSwitch, rail, pane, view, overflow }: SessionBarProps) {
  return (
    <GlassBar>
      {rail ? <PanelButton panel="rail" control={rail} inHeader /> : null}
      <Link
        href="/"
        className={cx(styles.back, rail && styles.fullTarget)}
        aria-label={othersNeedYou > 0 ? `All sessions, ${othersNeedYou} other${othersNeedYou === 1 ? "" : "s"} need you` : "All sessions"}
      >
        <Icon name="chevron-left" size={22} />
        <Badge count={othersNeedYou} className={styles.badge} />
      </Link>
      {edit ? (
        <EditableTitle title={title} standing={standing} agent={agent} edit={edit} onSwitch={onSwitch} />
      ) : (
        <button type="button" className={styles.title} onClick={onSwitch} aria-label={switchLabel(title, standing)}>
          <TitleText title={title} standing={standing} agent={agent} />
        </button>
      )}
      {view}
      {overflow}
      {pane ? <PanelButton panel="pane" control={pane} inHeader /> : null}
    </GlassBar>
  );
}
