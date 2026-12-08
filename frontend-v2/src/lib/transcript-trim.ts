"use client";

import { useStoredChoice } from "@waypoint/web-core/hooks/useStoredChoice";
import { DEFAULT_TRIM_CHOICE, TRIM_CHOICES, trimLimitFor } from "@waypoint/web-core/session/trim";

const KEY = "waypoint.transcript-event-limit";

export function useTrimLimit() {
  const [choice, setChoice] = useStoredChoice(KEY, TRIM_CHOICES, DEFAULT_TRIM_CHOICE);
  return { choice, setChoice, limit: trimLimitFor(choice) };
}
