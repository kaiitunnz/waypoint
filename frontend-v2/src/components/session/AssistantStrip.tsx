"use client";

import { ASSISTANT_MARK, type AssistantAction, type assistantStrip } from "@waypoint/web-core/assistant";

import { Strip } from "./attention/Strip";

interface AssistantStripProps {
  strip: NonNullable<ReturnType<typeof assistantStrip>>;
  onAction: (action: AssistantAction) => void;
}

export function AssistantStrip({ strip: { label, action }, onAction }: AssistantStripProps) {
  return <Strip glyph={ASSISTANT_MARK} label={label} action={action.label} ariaLabel={`${label}. ${action.label}`} onToggle={() => onAction(action.id)} />;
}
