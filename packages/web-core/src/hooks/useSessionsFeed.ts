"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  connectSessionsSocket,
  fetchInboxUnresolvedCount,
  fetchLiveSessions,
  fetchMessageSchedules,
  fetchPendingAsks,
  fetchSchedules,
  isAuthError,
  parseLiveSessionList,
} from "../api";
import { parseInboxUpdate, type InboxSubscribe } from "../inbox";
import { keepSocket, type KeptSocket } from "../keptSocket";
import { applyPendingAsksSnapshot, parsePendingAsksSnapshot } from "../pendingAsks";
import type { ConnectionState } from "../session/connection";
import { applySessionState, upsertLiveSession } from "../sessionHistory";
import type {
  MessageSchedule,
  PendingAsksSnapshot,
  ScheduledSession,
  SessionEnvelope,
  SessionRecord,
} from "../types";

export interface SessionsFeed {
  // Live and pinned sessions; null until the first list arrives. Exited history
  // is paged separately (sessionHistory).
  sessions: SessionRecord[] | null;
  // Why the first list did not arrive; null once one has, and while it is read again.
  loadError: unknown;
  reload: () => void;
  // Connects now, where the socket is waiting to try again.
  reconnect: () => void;
  historyRevision: string;
  pendingAsks: PendingAsksSnapshot | null;
  schedules: ScheduledSession[];
  messageSchedules: MessageSchedule[];
  // Bumped on every `board_update` frame, so board views can refetch.
  boardRevision: number;
  // Bumped on every `inbox_update` frame.
  inboxRevision: number;
  // Inbox items not yet resolved.
  inboxCount: number;
  // The `inbox_update` frames, and "reconnected" after a gap. Stable.
  subscribeInbox: InboxSubscribe;
  connection: ConnectionState;
  // Applied to the live list ahead of the next list frame.
  upsertSession: (session: SessionRecord) => void;
  removeSessions: (shouldRemove: (session: SessionRecord) => boolean) => void;
  patchSession: (id: string, change: (session: SessionRecord) => SessionRecord) => void;
}

const NO_SCHEDULES: ScheduledSession[] = [];
const NO_MESSAGE_SCHEDULES: MessageSchedule[] = [];

// Everything `/ws/sessions` carries, over one connection: the live session list,
// pending asks (docs/pending_asks.md), schedules, inbox and board activity. With
// `pauseWhenHidden` the socket of a page hidden a while is let go, what arrived is
// kept, and the page's return reads what it missed.
export function useSessionsFeed(
  host: string,
  token: string,
  { pauseWhenHidden = false }: { pauseWhenHidden?: boolean } = {},
): SessionsFeed {
  const pauses = useRef(pauseWhenHidden);
  useEffect(() => {
    pauses.current = pauseWhenHidden;
  }, [pauseWhenHidden]);
  const [sessions, setSessions] = useState<SessionRecord[] | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const readList = useRef<() => void>(() => {});
  const kept = useRef<KeptSocket | null>(null);
  const [historyRevision, setHistoryRevision] = useState("");
  const [pendingAsks, setPendingAsks] = useState<PendingAsksSnapshot | null>(null);
  const [schedules, setSchedules] = useState(NO_SCHEDULES);
  const [messageSchedules, setMessageSchedules] = useState(NO_MESSAGE_SCHEDULES);
  const [boardRevision, setBoardRevision] = useState(0);
  const [inboxRevision, setInboxRevision] = useState(0);
  const [inboxCount, setInboxCount] = useState(0);
  const inboxListeners = useRef(new Set<Parameters<InboxSubscribe>[0]>());
  const [connection, setConnection] = useState<ConnectionState>("connecting");

  useEffect(() => {
    if (!host || !token) {
      return;
    }
    let active = true;
    let countFrames = 0;
    let askAbort: AbortController | null = null;
    // A frame is newer than any REST seed that resolves after it.
    let listFrameSeen = false;
    let scheduleFrameSeen = false;
    let opened = false;

    const applyAsks = (incoming: PendingAsksSnapshot) => {
      if (active) setPendingAsks((held) => applyPendingAsksSnapshot(held, incoming));
    };
    const refreshAsks = () => {
      askAbort?.abort();
      const controller = new AbortController();
      askAbort = controller;
      fetchPendingAsks(host, token, controller.signal).then(applyAsks).catch(() => undefined);
    };
    const refreshCount = () => {
      const seen = countFrames;
      fetchInboxUnresolvedCount(host, token)
        .then((count) => {
          if (active && seen === countFrames) setInboxCount(count);
        })
        .catch(() => undefined);
    };

    const seedList = () => {
      setLoadError(null);
      fetchLiveSessions(host, token)
        .then((live) => {
          if (!active || listFrameSeen) return;
          setSessions(live.sessions);
          setHistoryRevision(live.historyRevision);
        })
        .catch((error: unknown) => {
          if (!isAuthError(error) && active && !listFrameSeen) setLoadError(error);
        });
    };
    readList.current = seedList;
    seedList();
    const seedSchedules = (replaceFrames: boolean) =>
      Promise.all([fetchSchedules(host, token), fetchMessageSchedules(host, token)])
        .then(([launches, messages]) => {
          if (!active || (scheduleFrameSeen && !replaceFrames)) return;
          setSchedules(launches);
          setMessageSchedules(messages);
        })
        .catch(() => undefined);
    seedSchedules(false);
    refreshAsks();
    refreshCount();

    const onMessage = (message: SessionEnvelope) => {
      switch (message.type) {
        case "session_list_update": {
          const live = parseLiveSessionList(message.payload);
          listFrameSeen = true;
          setSessions(live.sessions);
          setHistoryRevision(live.historyRevision);
          break;
        }
        case "session_state":
          applySessionState(host, message.payload.session as SessionRecord);
          break;
        case "pending_asks": {
          const parsed = parsePendingAsksSnapshot(message.payload);
          if (parsed) applyAsks(parsed);
          break;
        }
        case "schedule_list_update":
          scheduleFrameSeen = true;
          setSchedules(message.payload.schedules as ScheduledSession[]);
          if ("message_schedules" in message.payload) {
            setMessageSchedules(message.payload.message_schedules as MessageSchedule[]);
          }
          break;
        case "board_update":
          setBoardRevision((revision) => revision + 1);
          break;
        case "inbox_update": {
          const update = parseInboxUpdate(message.payload);
          const count = message.payload.unresolved_count;
          if (typeof count === "number") {
            countFrames += 1;
            setInboxCount(count);
          }
          setInboxRevision((revision) => revision + 1);
          inboxListeners.current.forEach((listener) => listener(update));
          break;
        }
      }
    };

    const socket = keepSocket(
      ({ onOpen, onClose }) => connectSessionsSocket(host, token, onMessage, undefined, { onOpen, onClose }),
      {
        pausesWhenHidden: () => pauses.current,
        onOpen: () => {
          if (active) setConnection("open");
          refreshAsks();
          // The socket replays the session list and asks on connect, not schedules,
          // board or inbox activity, so a reconnect re-reads what it missed. The count
          // is read on every open, for an item posted before the socket subscribed.
          refreshCount();
          if (opened) {
            seedSchedules(true);
            setBoardRevision((revision) => revision + 1);
            setInboxRevision((revision) => revision + 1);
            inboxListeners.current.forEach((listener) => listener("reconnected"));
          }
          opened = true;
        },
        onDown: () => {
          if (active) setConnection("reconnecting");
        },
      },
    );

    kept.current = socket;

    return () => {
      active = false;
      askAbort?.abort();
      socket.close();
      setSessions(null);
      setLoadError(null);
      setHistoryRevision("");
      setPendingAsks(null);
      setSchedules(NO_SCHEDULES);
      setMessageSchedules(NO_MESSAGE_SCHEDULES);
      setInboxCount(0);
      setConnection("connecting");
    };
  }, [host, token]);

  const subscribeInbox = useCallback<InboxSubscribe>((listener) => {
    const listeners = inboxListeners.current;
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }, []);

  const reload = useCallback(() => readList.current(), []);
  const reconnect = useCallback(() => kept.current?.retry(), []);

  const upsertSession = useCallback((session: SessionRecord) => {
    setSessions((current) => (current === null ? current : upsertLiveSession(current, session)));
  }, []);

  const removeSessions = useCallback((shouldRemove: (session: SessionRecord) => boolean) => {
    setSessions((current) => current?.filter((session) => !shouldRemove(session)) ?? current);
  }, []);

  const patchSession = useCallback((id: string, change: (session: SessionRecord) => SessionRecord) => {
    setSessions(
      (current) => current?.map((session) => (session.id === id ? change(session) : session)) ?? current,
    );
  }, []);

  return useMemo(
    () => ({
      sessions,
      // A list that has arrived outranks an earlier failed read.
      loadError: sessions === null ? loadError : null,
      reload,
      reconnect,
      historyRevision,
      pendingAsks,
      schedules,
      messageSchedules,
      boardRevision,
      inboxRevision,
      inboxCount,
      subscribeInbox,
      connection,
      upsertSession,
      removeSessions,
      patchSession,
    }),
    [
      sessions,
      loadError,
      reload,
      reconnect,
      historyRevision,
      pendingAsks,
      schedules,
      messageSchedules,
      boardRevision,
      inboxRevision,
      inboxCount,
      subscribeInbox,
      connection,
      upsertSession,
      removeSessions,
      patchSession,
    ],
  );
}
