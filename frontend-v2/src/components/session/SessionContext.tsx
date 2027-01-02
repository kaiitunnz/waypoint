"use client";

import { createContext, useContext } from "react";

import type { AskQuestionController } from "@waypoint/web-core/hooks/useAskQuestionState";

interface SessionContextValue {
  host: string;
  token: string;
  sessionId: string;
  // What links name the session's server by; null with no session.
  server: string | null;
  // The session's working directory: paths inside it read relative to it.
  cwd: string;
  // Who the agent's messages are from, for assistive technology.
  agentName: string;
  // Full density opens runs by themselves.
  full: boolean;
  // Structured transports have cards; the rest show raw events.
  structured: boolean;
  exited: boolean;
  // Opens the session's files, or null where the session has none to show.
  openFiles: (() => void) | null;
  // Opens a path the transcript shows (absolute, `~/` or relative) in the workspace explorer. `bare` marks a
  // link made out of plain text, which says nothing when the path is not in the workspace. Null where the
  // content has no session screen to open it in: the path then links to the explorer's own page.
  openPath: ((href: string, options?: { bare?: boolean }) => void) | null;
  // Opens a changed file's diff in the explorer; null as `openPath`.
  openDiff: ((path: string) => void) | null;
  // The stream's `socketOpens`; absent where no socket feeds the content.
  socketOpens?: number;
  // Tells the transcript the person sent something that shows no message at once.
  noteSend?: () => void;
  // Shows the terminal view, null where the session has none; left out away from the session's screen.
  openTerminal?: (() => void) | null;
}

// For cards outside a session screen, which has no explorer to open a path in.
export function detachedContext(host: string, token: string, server: string | null = null, sessionId = "", cwd = "", agentName = ""): SessionContextValue {
  return { host, token, server, sessionId, cwd, agentName, full: false, structured: true, exited: false, openFiles: null, openPath: null, openDiff: null };
}

const SessionContext = createContext<SessionContextValue | null>(null);

export const SessionContextProvider = SessionContext.Provider;

export function useSessionContext(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) {
    throw new Error("useSessionContext needs a SessionContextProvider");
  }
  return value;
}

// The path git lists for a file as the transcript prints it, null where git lists no such file. The function
// itself is null until git has been read, and is the same function while the listed paths are the same, so
// what reads it, a deleted file's diff link, is not drawn again with each refresh.
export type ListedChanges = (printed: string) => string | null;

const ListedChangesContext = createContext<ListedChanges | null>(null);

export const ListedChangesProvider = ListedChangesContext.Provider;

export function useListedChanges(): ListedChanges | null {
  return useContext(ListedChangesContext);
}

// One controller per session: the dock and the transcript card share its drafts and requests.
const AskControllerContext = createContext<AskQuestionController | null>(null);

export const AskControllerProvider = AskControllerContext.Provider;

export function useAskController(): AskQuestionController {
  const controller = useContext(AskControllerContext);
  if (!controller) throw new Error("useAskController needs an AskControllerProvider");
  return controller;
}

// Keeps the transcript's view still when something in it changes size without an
// aria-expanded control. Call it before the change.
const TranscriptHoldContext = createContext<(element: Element, closing: boolean) => void>(() => {});

export const TranscriptHoldProvider = TranscriptHoldContext.Provider;

export function useTranscriptHold() {
  return useContext(TranscriptHoldContext);
}
