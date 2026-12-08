"use client";

import { useMemo, useSyncExternalStore } from "react";

import { storedChoice } from "../storedFlag";

// `allowed` must be stable, such as a module constant.
export function useStoredChoice<T extends string>(key: string, allowed: readonly T[], fallback: T): [T, (value: T) => void] {
  const choice = useMemo(() => storedChoice(key, allowed, fallback), [key, allowed, fallback]);
  const value = useSyncExternalStore(choice.subscribe, choice.get, () => fallback);
  return [value, choice.set];
}
