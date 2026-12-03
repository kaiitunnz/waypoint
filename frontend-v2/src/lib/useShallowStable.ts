import { useMemo } from "react";

// The object while every one of its fields is unchanged, so a context value or a memo dependency
// built from a hook's fresh result object keeps one identity until something in it changes.
export function useShallowStable<T extends object>(value: T): T {
  // The fields are the dependencies, and an object's keys do not change between renders.
  // eslint-disable-next-line react-hooks/exhaustive-deps, react-hooks/use-memo
  return useMemo(() => value, Object.values(value));
}
