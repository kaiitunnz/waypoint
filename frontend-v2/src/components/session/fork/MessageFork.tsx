"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useForkOptions } from "@waypoint/web-core/hooks/useForkOptions";
import { forkableMessages, forkPointsAt, forkStartMessages, type ForkableMessages } from "@waypoint/web-core/session/fork";
import { canFork } from "@waypoint/web-core/session/send";
import type { EventRecord, ForkPoints, SessionRecord } from "@waypoint/web-core/types";

import { useShellData } from "@/lib/shell-data";

import { useForkSession } from "./forkHandoff";

// What a message's own menu can do.
export interface MessageFork {
  // The sequences of the messages that have a menu.
  forkable: ForkableMessages;
  // Those of the human's a fork can start with.
  startable: ForkableMessages;
  // The message whose fork is on its way, during which no other is taken.
  pending: number | null;
  // A fork that starts with the message's turn.
  from: (sequence: number) => void;
  upTo: (sequence: number) => void;
  // A fork that ends before the message, with its text in the fork's message box.
  edit: (sequence: number, text: string) => void;
}

const Context = createContext<MessageFork | null>(null);

// ``null`` where no message can be forked at.
export const useMessageFork = () => useContext(Context);

interface MessageForkProviderProps {
  session: SessionRecord | null;
  catalog: BackendCatalog;
  events: EventRecord[];
  children: ReactNode;
}

export function MessageForkProvider({ session, catalog, events, children }: MessageForkProviderProps) {
  const { host, token } = useShellData();
  const forkSession = useForkSession(session?.id ?? "");
  const options = useForkOptions(host, token, session, canFork(session, catalog));
  const forkable = useMemo(() => forkableMessages(events, options), [events, options]);
  const startable = useMemo(() => new Set(forkStartMessages(options, null, events).map((point) => point.sequence)), [events, options]);
  const [pending, setPending] = useState<number | null>(null);
  // Set at once, so that two choices made together take one.
  const forking = useRef(false);

  const fork = useCallback(
    async (sequence: number, points: ForkPoints | undefined, draft?: string) => {
      if (forking.current) return;
      forking.current = true;
      setPending(sequence);
      await forkSession(points, { draft });
      forking.current = false;
      setPending(null);
    },
    [forkSession],
  );

  const offered = forkable.size > 0;
  const value = useMemo<MessageFork | null>(
    () =>
      offered
        ? {
            forkable,
            startable,
            pending,
            from: (sequence) => void fork(sequence, forkPointsAt("from", sequence, options, events)),
            upTo: (sequence) => void fork(sequence, forkPointsAt("through", sequence, options, events)),
            edit: (sequence, text) => void fork(sequence, forkPointsAt("before", sequence, options, events), text),
          }
        : null,
    [offered, forkable, startable, pending, fork, options, events],
  );

  return <Context.Provider value={value}>{children}</Context.Provider>;
}
