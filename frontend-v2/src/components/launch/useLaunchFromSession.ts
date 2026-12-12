"use client";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useLaunchSource, type LaunchSourceState } from "@waypoint/web-core/hooks/useLaunchSource";
import { canStartFromSession, sessionBackendUnsupported } from "@waypoint/web-core/launch/sessionSource";
import { isSessionTarget } from "@waypoint/web-core/launchTargets";
import { agentModelLabel } from "@waypoint/web-core/sessionPresentation";
import type { Backend, SessionRecord } from "@waypoint/web-core/types";

import { handleAuthFailure } from "@/lib/auth";

export const SAME_AS_SESSION = "Same as this session";
export const INHERITED_NOT_SAVED = "Variables inherited from this session are not saved.";

// "Same as this session": the open session a launch can start from.
export interface SessionSourceInput {
  session: SessionRecord;
  // "Claude Code, Opus 5.5".
  sub: string;
  // The session's agent when the form's target cannot launch it.
  unsupported: Backend | null;
  // The session's variable rows, read once the form opens.
  settings: LaunchSourceState;
}

// The source offered while the form launches on the session's own target: its variables stay on that
// host, and the assistant's are never inherited. Nothing is read for a session that cannot be a source.
export function useLaunchFromSession(
  session: SessionRecord | undefined,
  host: string,
  token: string,
  targetId: string,
  launchable: Backend[],
  catalog: BackendCatalog,
): SessionSourceInput | null {
  const offered = session !== undefined && canStartFromSession(session) && isSessionTarget(session, targetId);
  const unsupported = session && offered ? sessionBackendUnsupported(session, launchable) : null;
  const settings = useLaunchSource(host, token, session?.id ?? "", offered && unsupported === null, handleAuthFailure);
  if (!session || !offered) return null;
  return { session, sub: agentModelLabel(session, catalog), unsupported, settings };
}
