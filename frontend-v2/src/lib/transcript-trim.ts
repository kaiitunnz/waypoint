"use client";

import { useStoredChoice } from "@waypoint/web-core/hooks/useStoredChoice";
import { useStoredFlag } from "@waypoint/web-core/hooks/useStoredFlag";
import { DEFAULT_TRIM_SIZE, TRIM_SIZES } from "@waypoint/web-core/session/trim";

const ENABLED_KEY = "waypoint.trim-transcripts";
const SIZE_KEY = "waypoint.trim-transcripts-size";

export function useTrimSettings() {
  const [enabled, setEnabled] = useStoredFlag(ENABLED_KEY, true);
  const [size, setSize] = useStoredChoice(SIZE_KEY, TRIM_SIZES, DEFAULT_TRIM_SIZE);
  // The loaded events past which a transcript is trimmed.
  const limit = enabled ? Number(size) : null;
  return { enabled, setEnabled, size, setSize, limit };
}
