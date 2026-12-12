"use client";

import { useMemo, useState, type RefObject } from "react";

import { useLaunchContext, type MeMemo } from "@waypoint/web-core/hooks/useLaunchContext";
import { resolveSessionTarget } from "@waypoint/web-core/launchTargets";
import type { SessionRecord } from "@waypoint/web-core/types";

import { LaunchDialog, type LaunchRequest } from "@/components/launch/LaunchDialog";
import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

const REQUEST: LaunchRequest = { mode: "new", preset: { kind: "default" } };

// The last read of `/api/me`, so the next form opens ready while the read repeats behind it.
const remembered: { current: MeMemo | null } = { current: null };

interface SessionLauncherProps {
  // The session as it was when the form opened, so the form does not follow its stream. None where the
  // backend has no such session: the form is then the home's.
  session: SessionRecord | null;
  returnFocus: RefObject<HTMLElement | null>;
  onClose: () => void;
}

// The home's launch form over a session: on the session's folder and target, with the default
// preset and "Same as this session". The target is the form's own, so the home's saved choice is untouched.
export default function SessionLauncher({ session, returnFocus, onClose }: SessionLauncherProps) {
  const { host, token, launchTargets } = useShellData();
  const [targetId, setTargetId] = useState(() =>
    session ? resolveSessionTarget(launchTargets.targets, session.launch_target_id, launchTargets.activeTargetId) : launchTargets.activeTargetId,
  );
  const activeTargetId = session ? targetId : launchTargets.activeTargetId;
  const launch = useLaunchContext(host, token, launchTargets.targets, activeTargetId, handleAuthFailure, remembered);
  const scope = useMemo(() => (session ? { activeTargetId: targetId, select: setTargetId } : undefined), [session, targetId]);
  return (
    <LaunchDialog
      request={REQUEST}
      launch={launch}
      onClose={onClose}
      scope={scope}
      fromSession={session ?? undefined}
      returnFocus={returnFocus}
      fill
    />
  );
}
