"use client";

import type { BackendCatalog } from "@waypoint/web-core/backends";
import { useLaunchSource, type LaunchSourceState } from "@waypoint/web-core/hooks/useLaunchSource";
import { canStartFromSession, sessionBackendUnsupported, sourceSubLabel } from "@waypoint/web-core/launch/sessionSource";
import type { Backend, SessionRecord } from "@waypoint/web-core/types";

import { handleAuthFailure } from "@/lib/auth";

export const SAME_AS_SESSION = "Same as this session";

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
  const offered = session !== undefined && canStartFromSession(session) && targetId === (session.launch_target_id ?? "");
  const unsupported = session && offered ? sessionBackendUnsupported(session, launchable) : null;
  const settings = useLaunchSource(host, token, session?.id ?? "", offered && unsupported === null, handleAuthFailure);
  if (!session || !offered) return null;
  return { session, sub: sourceSubLabel(session, catalog), unsupported, settings };
}
