"use client";

import { useMemo, useState, type RefObject } from "react";

import { useLaunchContext } from "@waypoint/web-core/hooks/useLaunchContext";
import { resolveSessionTarget } from "@waypoint/web-core/launchTargets";
import type { SessionRecord } from "@waypoint/web-core/types";

import { LaunchDialog, type LaunchRequest } from "@/components/launch/LaunchDialog";
import { ServerLauncher } from "@/components/launch/ServerLauncher";
import { useShellData } from "@/lib/shell-data";

const REQUEST: LaunchRequest = { mode: "new", preset: { kind: "default" } };

interface SessionLauncherProps {
  // The session as it was when the form opened, so the form does not follow its stream. None where the
  // session cannot be read: the form then has no source and starts on the home's target.
  session: SessionRecord | null;
  // Nothing is known of the session yet.
  waiting: boolean;
  returnFocus: RefObject<HTMLElement | null>;
  onClose: () => void;
}

// The home's launch form over a session: on the session's folder and target, with the default
// preset and "Same as this session". The target is the form's own, so the home's saved choice is untouched.
export default function SessionLauncher({ session, waiting, returnFocus, onClose }: SessionLauncherProps) {
  const { key, host, token, launchTargets } = useShellData();
  // Another server the form was moved to, which the session has no part in.
  const [server, setServer] = useState<string | null>(null);
  // The session's own target until the person picks another, resolved as the shell's targets arrive.
  const [picked, setPicked] = useState<string | null>(null);
  const targetId =
    picked ??
    (session
      ? resolveSessionTarget(launchTargets.targets, session.launch_target_id, launchTargets.activeTargetId)
      : launchTargets.activeTargetId);
  const launch = useLaunchContext(host, token, launchTargets.targets, targetId);
  const over = useMemo(
    () => ({ session, waiting, activeTargetId: targetId, selectTarget: setPicked }),
    [session, waiting, targetId],
  );
  if (server !== null && server !== key) {
    return (
      <ServerLauncher
        key={server}
        server={server}
        request={REQUEST}
        onPickServer={setServer}
        onClose={onClose}
        returnFocus={returnFocus}
      />
    );
  }
  return (
    <LaunchDialog
      request={REQUEST}
      launch={launch}
      onClose={onClose}
      over={over}
      returnFocus={returnFocus}
      onPickServer={setServer}
      fill
    />
  );
}
