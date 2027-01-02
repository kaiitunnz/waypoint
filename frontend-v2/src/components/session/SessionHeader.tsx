"use client";

import type { ReactNode } from "react";

import type { TitleEditControls } from "@waypoint/web-core/hooks/useTitleEdit";
import type { FixedHeading } from "@waypoint/web-core/session/screenChrome";
import type { SessionStanding } from "@waypoint/web-core/sessionPresentation";

import { GlassBar } from "@/components/ui/GlassBar";
import { Icon } from "@/components/ui/Icon";

import { PanelButton, type PanelControl } from "./PanelButton";
import { ScreenHeading } from "./ScreenHeading";
import { SessionStatusLine } from "./SessionStatusLine";
import { TitleInput } from "./TitleInput";
import { useSessionTitle, type SessionTitleSource } from "./useSessionTitle";
import styles from "./SessionHeader.module.css";

interface SessionHeaderProps extends SessionTitleSource {
  standing: SessionStanding | null;
  agent: string;
  onSwitch: () => void;
  // Absent on a screen without the session rail.
  rail?: PanelControl;
  pane: PanelControl;
  view: ReactNode;
  density: ReactNode;
  overflow: ReactNode;
  // Takes the title's place.
  heading: FixedHeading | null;
  // Beside that heading.
  headingExtra?: ReactNode;
}

interface EditableTitleProps {
  title: string;
  edit: TitleEditControls;
  onSwitch: () => void;
}

function EditableTitle({ title, edit, onSwitch }: EditableTitleProps) {
  const { editing, start, triggerRef, inputProps } = edit;
  return (
    <div className={styles.titleRow}>
      {editing ? (
        <span className={styles.field}>
          <span className={styles.sizer} aria-hidden="true">
            {inputProps.value}
          </span>
          <TitleInput {...inputProps} />
        </span>
      ) : (
        <button ref={triggerRef} type="button" className={styles.rename} onClick={start} aria-label={`${title}. Rename session`}>
          <span className={styles.name}>{title}</span>
        </button>
      )}
      <button
        type="button"
        className={styles.switcher}
        title="Switch session"
        aria-label="Switch session"
        aria-haspopup="dialog"
        // The blur that saves would move this button before the click lands.
        onMouseDown={editing ? (event) => event.preventDefault() : undefined}
        onClick={(event) => {
          // Taking the focus saves an open field, and gives the switcher somewhere to return it.
          event.currentTarget.focus();
          onSwitch();
        }}
      >
        <Icon name="chevron-down" size={14} strokeWidth={2} />
      </button>
    </div>
  );
}

export function SessionHeader({ session, agentName, rename, standing, agent, onSwitch, rail, pane, view, density, overflow, heading, headingExtra }: SessionHeaderProps) {
  const { title, edit } = useSessionTitle({ session: heading ? null : session, agentName, rename });
  return (
    <GlassBar>
      <div className={styles.bar}>
        {rail ? <PanelButton panel="rail" control={rail} inHeader /> : null}
        <div className={styles.ttl}>
          {heading ? (
            <ScreenHeading {...heading} nameClass={styles.name} extra={headingExtra} />
          ) : edit ? (
            <EditableTitle title={title} edit={edit} onSwitch={onSwitch} />
          ) : (
            <button
              type="button"
              className={styles.switch}
              onClick={onSwitch}
              title="Switch session"
              aria-label={`${title}. Switch session`}
            >
              <span className={styles.name}>{title}</span>
              <Icon name="chevron-down" size={14} strokeWidth={2} />
            </button>
          )}
          {standing ? <SessionStatusLine standing={standing} agent={agent} className={styles.sub} /> : null}
        </div>
        {density}
        {view}
        {overflow}
        <PanelButton panel="pane" control={pane} inHeader />
      </div>
    </GlassBar>
  );
}
