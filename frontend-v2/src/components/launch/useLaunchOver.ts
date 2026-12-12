"use client";

import { useEffect } from "react";

import type { LaunchContext } from "@waypoint/web-core/hooks/useLaunchContext";
import { useLaunchSource, type LaunchSourceState } from "@waypoint/web-core/hooks/useLaunchSource";
import type { LaunchTargetsState } from "@waypoint/web-core/hooks/useLaunchTargets";
import { canStartFromSession, sessionBackendUnsupported } from "@waypoint/web-core/launch/sessionSource";
import { isSessionTarget } from "@waypoint/web-core/launchTargets";
import { agentModelLabel } from "@waypoint/web-core/sessionPresentation";
import type { Backend, SessionRecord } from "@waypoint/web-core/types";

import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

// A launch form over an open session: the session it starts from, and the launch target it has of its
// own, so choosing one there leaves the home's saved selection alone.
export interface LaunchOver extends Pick<LaunchTargetsState, "activeTargetId" | "selectTarget"> {
  // None where the backend knows no such session.
  session: SessionRecord | null;
  // Nothing is known of the session yet: the form waits for it.
  waiting?: boolean;
}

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

// The target a form launches on, with the session's folder and source when it is over a session. The
// folder and the variables belong to the session's own host, so both apply only on its own target.
// Without `over` the form launches on the home's saved target.
export function useLaunchOver(over: LaunchOver | undefined, launch: LaunchContext) {
  const { host, token, launchTargets } = useShellData();
  const { activeTargetId: targetId, selectTarget } = over ?? launchTargets;
  const activeTarget = launchTargets.targets.find((target) => target.id === targetId) ?? null;
  // The shared list checks its own active target; a form's own target is checked here.
  const { checkTarget } = launchTargets;
  const needsCheck = over !== undefined && activeTarget?.auth === "password";
  useEffect(() => {
    if (needsCheck) checkTarget(targetId);
  }, [needsCheck, targetId, checkTarget]);

  const own = over?.session && isSessionTarget(over.session, targetId) ? over.session : null;
  // The assistant's variables are never inherited, so nothing is read for it.
  const offered = own !== null && canStartFromSession(own);
  const unsupported = own && offered ? sessionBackendUnsupported(own, launch.defaults.launchableBackends) : null;
  const settings = useLaunchSource(host, token, own?.id ?? "", offered && unsupported === null, handleAuthFailure);
  const source: SessionSourceInput | null =
    own && offered ? { session: own, sub: agentModelLabel(own, launch.catalog), unsupported, settings } : null;
  return { targetId, selectTarget, activeTarget, folder: own?.cwd ?? null, source };
}
