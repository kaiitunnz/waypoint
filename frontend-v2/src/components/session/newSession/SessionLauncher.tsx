"use client";

import { useMemo, useState, type RefObject } from "react";

import { useLaunchContext } from "@waypoint/web-core/hooks/useLaunchContext";
import { resolveSessionTarget } from "@waypoint/web-core/launchTargets";
import type { SessionRecord } from "@waypoint/web-core/types";

import { LaunchDialog, type LaunchRequest } from "@/components/launch/LaunchDialog";
import { handleAuthFailure } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";

const REQUEST: LaunchRequest = { mode: "new", preset: { kind: "default" } };

interface SessionLauncherProps {
  session: SessionRecord;
  returnFocus: RefObject<HTMLElement | null>;
  onClose: () => void;
}

// The home's launch form over a session: on the session's folder and target, with the default
// preset and "Same as this session". The target is the form's own, so the home's saved choice is untouched.
export default function SessionLauncher({ session, returnFocus, onClose }: SessionLauncherProps) {
  const { host, token, launchTargets } = useShellData();
  const [targetId, setTargetId] = useState(
    () => resolveSessionTarget(launchTargets.targets, session.launch_target_id, launchTargets.activeTargetId).targetId,
  );
  const launch = useLaunchContext(host, token, launchTargets.targets, targetId, handleAuthFailure);
  const scope = useMemo(() => ({ activeTargetId: targetId, select: setTargetId }), [targetId]);
  return (
    <LaunchDialog
      request={REQUEST}
      launch={launch}
      onClose={onClose}
      scope={scope}
      fromSession={session}
      returnFocus={returnFocus}
    />
  );
}
