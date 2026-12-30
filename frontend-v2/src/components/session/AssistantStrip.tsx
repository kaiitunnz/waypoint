"use client";

import { assistantStrip, type AssistantAction } from "@waypoint/web-core/assistant";
import type { SessionStatus } from "@waypoint/web-core/types";

import { Strip } from "./attention/Strip";
import styles from "./AssistantStrip.module.css";

interface AssistantStripProps {
  status: SessionStatus;
  supportsReattach: boolean;
  onAction: (action: AssistantAction) => void;
}

const ACTION_LABEL = { reconnect: "Reconnect", clear: "Clear context" } as const;

// Above the composer while the assistant is not running.
export function AssistantStrip({ status, supportsReattach, onAction }: AssistantStripProps) {
  const strip = assistantStrip(status, supportsReattach);
  if (!strip) return null;
  const action = ACTION_LABEL[strip.action];
  return (
    <div className={styles.strip}>
      <Strip glyph="⁂" label={strip.label} action={action} ariaLabel={`${strip.label}. ${action}`} onToggle={() => onAction(strip.action)} />
    </div>
  );
}
