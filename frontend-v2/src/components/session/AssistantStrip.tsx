"use client";

import { ASSISTANT_MARK, assistantStrip, type AssistantAction } from "@waypoint/web-core/assistant";
import type { SessionStatus } from "@waypoint/web-core/types";

import { Strip } from "./attention/Strip";
import styles from "./AssistantStrip.module.css";

interface AssistantStripProps {
  status: SessionStatus;
  supportsReattach: boolean;
  onAction: (action: AssistantAction) => void;
}

// Above the composer while the assistant is not running.
export function AssistantStrip({ status, supportsReattach, onAction }: AssistantStripProps) {
  const strip = assistantStrip(status, supportsReattach);
  if (!strip) return null;
  const { id, label } = strip.action;
  return (
    <div className={styles.strip}>
      <Strip glyph={ASSISTANT_MARK} label={strip.label} action={label} ariaLabel={`${strip.label}. ${label}`} onToggle={() => onAction(id)} />
    </div>
  );
}
