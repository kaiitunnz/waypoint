"use client";

import { useState } from "react";

import { keepTurnKeys, NO_TURN_KEYS, type TranscriptTurn } from "../session/turns";

// The turns under keys that survive a trim of the transcript's head. `turns` must be
// memoized: a new array is taken for a new transcript.
export function useStableTurnKeys(turns: TranscriptTurn[]): TranscriptTurn[] {
  const [kept, setKept] = useState(() => ({ of: turns, ...keepTurnKeys(turns, NO_TURN_KEYS) }));
  if (kept.of === turns) return kept.turns;
  const next = { of: turns, ...keepTurnKeys(turns, kept.keys) };
  setKept(next);
  return next.turns;
}
