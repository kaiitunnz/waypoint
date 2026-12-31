"use client";

import { useEffect, useState } from "react";

import { getForkOptions } from "../api";
import { isWorkingStatus } from "../sessionPresentation";
import type { ForkOptions, SessionRecord } from "../types";

// The turns seen to end. A turn that starts changes nothing to read.
export interface TurnEnds {
  working: boolean;
  ended: number;
}

export function countTurnEnds(seen: TurnEnds, working: boolean): TurnEnds {
  return seen.working === working ? seen : { working, ended: seen.ended + (working ? 0 : 1) };
}

// Where a session's fork can start and end, read once, then again when a turn ends or the
// session moves to another conversation, as a compaction or a clear changes the answer.
// ``null`` until read, and for a session that offers no fork.
export function useForkOptions(host: string, token: string, session: SessionRecord | null, offered: boolean): ForkOptions | null {
  const [read, setRead] = useState<{ sessionId: string; options: ForkOptions } | null>(null);
  const sessionId = offered && session ? session.id : null;
  const thread = session?.transport_state.thread_id;
  const working = session ? isWorkingStatus(session.status) : false;
  const [turns, setTurns] = useState<TurnEnds>({ working, ended: 0 });
  const counted = countTurnEnds(turns, working);
  if (counted !== turns) setTurns(counted);

  useEffect(() => {
    if (sessionId === null) return;
    let stale = false;
    getForkOptions(host, token, sessionId).then(
      (options) => {
        if (!stale) setRead({ sessionId, options });
      },
      // Without an answer no message offers a fork; the next turn asks again.
      () => undefined,
    );
    return () => {
      stale = true;
    };
  }, [host, token, sessionId, thread, turns.ended]);

  return read && read.sessionId === sessionId ? read.options : null;
}
