"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { flushSync } from "react-dom";

import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import type { TitleEditControls } from "@waypoint/web-core/hooks/useTitleEdit";
import type { FixedHeading } from "@waypoint/web-core/session/screenChrome";
import type { SessionStanding } from "@waypoint/web-core/sessionPresentation";

import { Badge } from "@/components/ui/Badge";
import { GlassBar } from "@/components/ui/GlassBar";
import { Icon } from "@/components/ui/Icon";
import { cx } from "@/lib/cx";

import { PanelButton, type PanelControl } from "./PanelButton";
import { ScreenHeading } from "./ScreenHeading";
import { SessionStatusLine } from "./SessionStatusLine";
import { TitleInput } from "./TitleInput";
import { useSessionTitle, type SessionTitleSource } from "./useSessionTitle";
import styles from "./SessionBar.module.css";

interface SessionBarProps extends SessionTitleSource {
  standing: SessionStanding | null;
  agent: string;
  othersNeedYou: number;
  onSwitch: () => void;
  // Where there is room for the side panels beside the conversation.
  rail?: PanelControl;
  pane?: PanelControl;
  view: ReactNode;
  overflow: ReactNode;
  // Takes the title's place.
  heading: FixedHeading | null;
  // Beside that heading.
  headingExtra?: ReactNode;
}

interface TitleProps {
  title: string;
  standing: SessionStanding | null;
  agent: string;
  edit: TitleEditControls | null;
  onSwitch: () => void;
}

function Title({ title, standing, agent, edit, onSwitch }: TitleProps) {
  const [held, setHeld] = useState(false);
  const press = useLongPress(
    () => setHeld(true),
    (lifted) => {
      // Flushed, so the field takes the focus within the release.
      flushSync(() => {
        setHeld(false);
        if (lifted) edit?.start();
      });
    },
  );
  if (edit?.editing) {
    return (
      <span className={styles.field}>
        <TitleInput {...edit.inputProps} />
      </span>
    );
  }
  return (
    <button
      {...(edit ? press : null)}
      ref={edit?.triggerRef}
      type="button"
      className={cx(styles.title, held && styles.held)}
      onClick={onSwitch}
      aria-label={standing ? `${title}. ${standing.word}. Switch session` : `${title}. Switch session`}
    >
      <span className={styles.nameRow}>
        <span className={styles.name}>{title}</span>
        <Icon name="chevron-down" size={14} strokeWidth={2} />
      </span>
      {standing ? <SessionStatusLine standing={standing} agent={agent} className={styles.sub} /> : null}
    </button>
  );
}

// Touch has no nav rail, so this header holds the way back.
export function SessionBar({ session, agentName, rename, standing, agent, othersNeedYou, onSwitch, rail, pane, view, overflow, heading, headingExtra }: SessionBarProps) {
  const { title, edit } = useSessionTitle({ session: heading ? null : session, agentName, rename });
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
      {heading ? (
        <div className={styles.title}>
          <ScreenHeading {...heading} nameClass={styles.name} extra={headingExtra} />
          {standing ? <SessionStatusLine standing={standing} agent={agent} className={styles.sub} /> : null}
        </div>
      ) : (
        <Title title={title} standing={standing} agent={agent} edit={edit} onSwitch={onSwitch} />
      )}
      {view}
      {overflow}
      {pane ? <PanelButton panel="pane" control={pane} inHeader /> : null}
    </GlassBar>
  );
}
