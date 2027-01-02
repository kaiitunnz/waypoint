import { useState } from "react";

// `next` as the list last returned, while it holds the same items in the same order.
export function useStableList<T>(next: T[]): T[] {
  const [held, setHeld] = useState(next);
  const same = held.length === next.length && held.every((item, index) => item === next[index]);
  if (!same) setHeld(next);
  return same ? held : next;
}
