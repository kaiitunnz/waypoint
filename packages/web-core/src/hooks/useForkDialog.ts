"use client";

import { useCallback, useEffect, useState } from "react";

import { fetchEvents, getForkOptions, isAuthError } from "../api";
import { olderForkMessages } from "../session/fork";
import type { EventRecord, ForkOptions } from "../types";

// How many messages one read of the dialog's lists takes.
const PAGE = 50;

interface Loaded {
  options: ForkOptions;
  events: EventRecord[];
  hasOlder: boolean;
}

export interface ForkSource {
  // ``null`` until both are read.
  loaded: Loaded | null;
  failed: string | null;
  retry: () => void;
  // Reads the messages before those held, unless a read runs; ``null`` while none of those can
  // be forked at.
  older: (() => void) | null;
  loadingOlder: boolean;
}

// What the fork dialog lists for a session: its choices and its newest messages, older ones on
// request. ``onAuthFailure`` must keep its identity.
export function useForkDialog(host: string, token: string, sessionId: string, onAuthFailure: () => void): ForkSource {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [reading, setReading] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const report = useCallback(
    (error: unknown, fallback: string) => {
      if (isAuthError(error)) onAuthFailure();
      else setFailed(error instanceof Error ? error.message : fallback);
    },
    [onAuthFailure],
  );

  useEffect(() => {
    let stale = false;
    setFailed(null);
    Promise.all([getForkOptions(host, token, sessionId), fetchEvents(host, token, sessionId, { messages: PAGE })]).then(
      ([options, page]) => {
        if (!stale) setLoaded({ options, events: page.events, hasOlder: page.has_more });
      },
      (error) => {
        if (!stale) report(error, "Couldn't read where the fork can start and end");
      },
    );
    return () => {
      stale = true;
    };
  }, [host, token, sessionId, attempt, report]);

  const oldest = loaded?.events[0]?.sequence;
  const older =
    loaded?.hasOlder && oldest !== undefined && olderForkMessages(loaded.events, loaded.options)
      ? () => {
          if (reading) return;
          setReading(true);
          setFailed(null);
          fetchEvents(host, token, sessionId, { messages: PAGE, beforeSequence: oldest })
            .then(
              (page) =>
                setLoaded((held) =>
                  held ? { ...held, events: [...page.events.filter((event) => event.sequence < oldest), ...held.events], hasOlder: page.has_more } : held,
                ),
              (error) => report(error, "Couldn't load older messages"),
            )
            .finally(() => setReading(false));
        }
      : null;

  const retry = useCallback(() => setAttempt((count) => count + 1), []);

  return { loaded, failed, retry, older, loadingOlder: reading };
}
