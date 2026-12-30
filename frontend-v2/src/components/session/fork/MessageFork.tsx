"use client";

import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef, type ReactNode } from "react";
import { useRouter } from "next/navigation";

import { forkSession } from "@waypoint/web-core/api";
import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useForkOptions } from "@waypoint/web-core/hooks/useForkOptions";
import { draftStore } from "@waypoint/web-core/session/draftStore";
import { forkableMessages, forkPointsAt, forkStartMessages, type ForkableMessages } from "@waypoint/web-core/session/fork";
import { canFork } from "@waypoint/web-core/session/send";
import type { EventRecord, ForkPoints, SessionRecord } from "@waypoint/web-core/types";

import { useFailureToast } from "@/lib/useFailureToast";
import { useShellData } from "@/lib/shell-data";

// What a message's own menu can do.
export interface MessageFork {
  // The sequences of the messages that have a menu.
  forkable: ForkableMessages;
  // Those of the human's a fork can start with.
  startable: ForkableMessages;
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
  const router = useRouter();
  const reportFailure = useFailureToast();
  const options = useForkOptions(host, token, session, canFork(session, catalog));
  const forkable = useMemo(() => forkableMessages(events, options), [events, options]);
  const startable = useMemo(() => new Set(forkStartMessages(options, null, events).map((point) => point.sequence)), [events, options]);
  // Read when a menu entry is chosen, so a new event does not redraw every message.
  const latest = useRef({ events, options });
  useLayoutEffect(() => {
    latest.current = { events, options };
  });
  const forking = useRef(false);

  const fork = useCallback(
    async (points: ForkPoints | undefined, draft?: string) => {
      if (!session || forking.current) return;
      forking.current = true;
      try {
        const made = await forkSession(host, token, session.id, points);
        if (draft !== undefined) draftStore.write(host, made.id, draft);
        router.push(`/session/${made.id}`);
      } catch (error) {
        reportFailure(error, "Couldn't fork the session");
      } finally {
        forking.current = false;
      }
    },
    [host, token, session, router, reportFailure],
  );

  const offered = forkable.size > 0;
  const value = useMemo<MessageFork | null>(
    () =>
      offered
        ? {
            forkable,
            startable,
            from: (sequence) => void fork(forkPointsAt("from", sequence, latest.current.options, latest.current.events)),
            upTo: (sequence) => void fork(forkPointsAt("through", sequence, latest.current.options, latest.current.events)),
            edit: (sequence, text) => void fork(forkPointsAt("before", sequence, latest.current.options, latest.current.events), text),
          }
        : null,
    [offered, forkable, startable, fork],
  );

  return <Context.Provider value={value}>{children}</Context.Provider>;
}
