"use client";

import { useMemo } from "react";

import {
  deleteExitedSessions,
  deleteSession,
  isAuthError,
  postAction,
  setSessionPinned,
  setSessionTitle,
} from "../api";
import { ConnectCancelled, type Connected } from "../errors";
import { revertTitle } from "../sessionActions";
import { draftStore } from "../session/draftStore";
import { unsentStore } from "../session/unsentStore";
import {
  applySessionState,
  forgetHistorySession,
  invalidateSessionHistory,
} from "../sessionHistory";
import type { SessionRecord } from "../types";
import type { SessionsFeed } from "./useSessionsFeed";

export interface SessionActions {
  // `onUpdated` receives the session record the server returns.
  setPinned: (sessionId: string, pinned: boolean, onUpdated?: (session: SessionRecord) => void) => Promise<void>;
  rename: (session: SessionRecord, title: string, onUpdated?: (session: SessionRecord) => void) => Promise<void>;
  // `terminate`, `remove` and `removeExited` reject with the failure, which the confirmation that
  // asked for them says.
  terminate: (sessionId: string) => Promise<void>;
  reattach: (sessionId: string) => Promise<void>;
  // `onRemoved` runs once the server has deleted the session.
  remove: (sessionId: string, onRemoved?: () => void) => Promise<void>;
  removeExited: () => Promise<void>;
  // Puts a session record another change returned, such as applied settings, in the live
  // list and the history cache.
  recordUpdate: (session: SessionRecord) => void;
}

type FeedMutations = Pick<SessionsFeed, "upsertSession" | "removeSessions" | "patchSession">;

// Actions on a session. `setPinned`, `rename` and `reattach` report a failure to
// `onError` as a message, and an expired token to `onAuthFailure`. Each action updates the live list and
// the history cache right away, ahead of the server's next list frame.
export function useSessionActions(
  host: string,
  token: string,
  feed: FeedMutations,
  onError: (message: string) => void,
  onAuthFailure?: () => void,
  // Where given, reconnecting asks for the host's password when it needs one.
  connected?: Connected,
): SessionActions {
  const { upsertSession, removeSessions, patchSession } = feed;
  return useMemo(() => {
    async function attempt(run: () => Promise<void>, fallback: string, onFail?: () => void) {
      try {
        await run();
      } catch (error) {
        onFail?.();
        if (error instanceof ConnectCancelled) return;
        if (isAuthError(error)) {
          onAuthFailure?.();
          return;
        }
        onError(error instanceof Error ? error.message : fallback);
      }
    }
    const recordUpdate = (updated: SessionRecord) => {
      upsertSession(updated);
      applySessionState(host, updated);
    };
    return {
      recordUpdate,
      setPinned: (sessionId, pinned, onUpdated) =>
        attempt(async () => {
          const updated = await setSessionPinned(host, token, sessionId, pinned);
          recordUpdate(updated);
          onUpdated?.(updated);
        }, "failed to update pin"),
      rename: (session, title, onUpdated) => {
        patchSession(session.id, (current) => ({ ...current, title }));
        return attempt(
          async () => {
            const updated = await setSessionTitle(host, token, session.id, title);
            patchSession(session.id, () => updated);
            applySessionState(host, updated);
            onUpdated?.(updated);
          },
          "failed to update title",
          () => patchSession(session.id, (current) => revertTitle(current, title, session.title)),
        );
      },
      terminate: (sessionId) => postAction(host, token, sessionId, "terminate"),
      reattach: (sessionId) => {
        const reattach = () => postAction(host, token, sessionId, "reattach");
        return attempt(() => (connected ? connected(reattach) : reattach()), "failed to reconnect");
      },
      remove: async (sessionId, onRemoved) => {
        await deleteSession(host, token, sessionId);
        removeSessions((session) => session.id === sessionId);
        forgetHistorySession(host, sessionId);
        draftStore.forget(host, sessionId);
        unsentStore.forget(host, sessionId);
        onRemoved?.();
      },
      removeExited: async () => {
        await deleteExitedSessions(host, token);
        // The server deletes in the background; each deletion's list frame moves
        // the counts, and this drops the rows already on screen.
        removeSessions((session) => session.status === "exited");
        invalidateSessionHistory(host);
      },
    };
  }, [host, token, upsertSession, removeSessions, patchSession, onError, onAuthFailure, connected]);
}
