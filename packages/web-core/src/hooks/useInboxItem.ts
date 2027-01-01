"use client";

import { useCallback, useEffect, useState } from "react";

import { connectInboxSocket, deleteInboxItem, fetchInboxItem, isAuthError, markInboxRead } from "../api";
import { fresherInboxItem, parseInboxUpdate } from "../inbox";
import type { InboxItem, SessionEnvelope } from "../types";

interface InboxItemOptions {
  host: string;
  token: string;
  itemId: string;
  // Must be stable: a new one re-reads the item and restarts its socket.
  onAuthFailure: () => void;
  // Takes a failed delete, so the item stays on screen.
  onRemoveError?: (reason: unknown) => void;
}

export interface InboxItemState {
  // Null until read and after a deletion.
  item: InboxItem | null;
  gone: boolean;
  error: string | null;
  // Reads an item again that did not load.
  retry: () => void;
  // How many times the item's socket has opened: what failed to load is tried again after a new one.
  socketOpens: number;
  // Resolves true once deleted; a failure goes to `onRemoveError`, else `error`.
  remove: () => Promise<boolean>;
}

// One inbox item: read, marked read, and kept current over its own socket.
export function useInboxItem({
  host,
  token,
  itemId,
  onAuthFailure,
  onRemoveError,
}: InboxItemOptions): InboxItemState {
  const [item, setItem] = useState<InboxItem | null>(null);
  const [gone, setGone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [socketOpens, setSocketOpens] = useState(0);
  const [reads, setReads] = useState(0);
  const retry = useCallback(() => setReads((count) => count + 1), []);

  useEffect(() => {
    let active = true;
    setItem(null);
    setGone(false);
    setError(null);
    fetchInboxItem(host, token, itemId)
      .then((value) => {
        if (active) setItem((current) => fresherInboxItem(current, value));
      })
      .catch((reason) => {
        if (!active) return;
        if (isAuthError(reason)) {
          onAuthFailure();
          return;
        }
        setError(reason instanceof Error ? reason.message : "failed to load item");
      });
    markInboxRead(host, token, itemId).catch(() => {});
    return () => {
      active = false;
    };
  }, [host, token, itemId, onAuthFailure, reads]);

  useEffect(() => {
    let active = true;
    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;

    function connect() {
      socket = connectInboxSocket(
        host,
        token,
        itemId,
        (message: SessionEnvelope) => {
          if (message.type !== "inbox_update") return;
          const update = parseInboxUpdate(message.payload);
          if (update.deleted) {
            setGone(true);
            setItem(null);
            return;
          }
          if (update.item) setItem(update.item);
        },
        () => {
          if (active) onAuthFailure();
        },
        {
          onOpen: () => {
            attempt = 0;
            if (active) setSocketOpens((opens) => opens + 1);
          },
          onClose: () => {
            if (!active) return;
            const delay = Math.min(15000, 500 * 2 ** attempt);
            attempt += 1;
            reconnectTimer = setTimeout(connect, delay);
          },
        },
      );
    }
    connect();

    return () => {
      active = false;
      if (reconnectTimer !== null) clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [host, token, itemId, onAuthFailure]);

  const remove = useCallback(
    () =>
      deleteInboxItem(host, token, itemId)
        .then(() => true)
        .catch((reason) => {
          if (isAuthError(reason)) onAuthFailure();
          else if (onRemoveError) onRemoveError(reason);
          else setError(reason instanceof Error ? reason.message : "failed to delete");
          return false;
        }),
    [host, token, itemId, onAuthFailure, onRemoveError],
  );

  return { item, gone, error, retry, socketOpens, remove };
}
