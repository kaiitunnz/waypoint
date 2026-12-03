"use client";

import { useMediaQuery } from "@waypoint/web-core/hooks/use-media-query";
import { isPhoneLayout, MULTI_COLUMN_QUERY, POINTER_QUERY } from "@waypoint/web-core/layoutRules";

// Callers render below AuthGate, in the browser only, so these are right from
// their first render; the stylesheets settle the first paint.

export function usePointerUI(): boolean {
  return useMediaQuery(POINTER_QUERY);
}

export function useMultiColumn(): boolean {
  return useMediaQuery(MULTI_COLUMN_QUERY);
}

export function usePhoneLayout(): boolean {
  const pointer = usePointerUI();
  const multiColumn = useMultiColumn();
  return isPhoneLayout(pointer, multiColumn);
}
