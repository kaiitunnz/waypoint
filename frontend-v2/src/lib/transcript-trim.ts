"use client";

import { useStoredChoice } from "@waypoint/web-core/hooks/useStoredChoice";
import { useStoredFlag } from "@waypoint/web-core/hooks/useStoredFlag";
import { DEFAULT_TRIM_SIZE, TRIM_SIZES } from "@waypoint/web-core/session/trim";

const ENABLED_KEY = "waypoint.trim-transcripts";
const SIZE_KEY = "waypoint.trim-transcripts-size";

// Whether a long transcript drops its oldest turns, and past how many loaded events.
export function useTrimSettings() {
  const [enabled, setEnabled] = useStoredFlag(ENABLED_KEY, true);
  const [size, setSize] = useStoredChoice(SIZE_KEY, TRIM_SIZES, DEFAULT_TRIM_SIZE);
  return { enabled, setEnabled, size, setSize };
}
